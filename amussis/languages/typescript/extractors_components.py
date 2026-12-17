"""TSX component extraction and passthrough detection helpers."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from pathlib import Path

from amussis.base.discovery.source import find_tsx_files
from amussis.base.discovery.paths import get_project_root
from amussis.engine.detectors.base import ClassInfo
from amussis.engine.detectors.passthrough import (
    classify_params,
    classify_passthrough_tier,
)

logger = logging.getLogger(__name__)

_COMPONENT_PATTERNS = [
    re.compile(
        r"(?:export\s+)?(?:const|let)\s+(\w+)"
        r"(?:\s*:\s*React\.FC\w*<[^>]*>)?"
        r"\s*=\s*\(\s*\{([^}]*)\}",
        re.DOTALL,
    ),
    re.compile(
        r"(?:export\s+)?function\s+(\w+)\s*\(\s*\{([^}]*)\}",
        re.DOTALL,
    ),
]


def extract_ts_components(path: Path) -> list[ClassInfo]:
    """Extract React component hook metrics from TSX files."""
    results = []
    for filepath in find_tsx_files(path):
        try:
            p = (
                Path(filepath)
                if Path(filepath).is_absolute()
                else get_project_root() / filepath
            )
            content = p.read_text()
            lines = content.splitlines()
            loc = len(lines)
            if loc < 100:
                continue

            context_hooks = len(re.findall(r"use\w+Context\s*\(", content))
            use_effects = len(re.findall(r"useEffect\s*\(", content))
            use_states = len(re.findall(r"useState\s*[<(]", content))
            use_refs = len(re.findall(r"useRef\s*[<(]", content))
            all_use_hooks = len(re.findall(r"use[A-Z]\w+\s*\(", content))
            custom_hooks = max(
                0, all_use_hooks - context_hooks - use_effects - use_states - use_refs
            )

            results.append(
                ClassInfo(
                    name=Path(filepath).stem,
                    file=filepath,
                    line=1,
                    loc=loc,
                    metrics={
                        "context_hooks": context_hooks,
                        "use_effects": use_effects,
                        "use_states": use_states,
                        "use_refs": use_refs,
                        "custom_hooks": custom_hooks,
                        "hook_total": context_hooks
                        + use_effects
                        + use_states
                        + use_refs,
                    },
                )
            )
        except (OSError, UnicodeDecodeError) as exc:
            logger.debug(
                "Skipping unreadable TSX file %s in component extraction: %s",
                filepath,
                exc,
            )
            continue
    return results


def extract_props(destructured: str) -> list[str]:
    """Extract prop names from a destructuring pattern."""
    props = []
    cleaned = re.sub(
        r":\s*(?:React\.\w+(?:<[^>]*>)?|\w+(?:<[^>]*>)?(?:\[\])?)", "", destructured
    )
    for token in cleaned.split(","):
        token = token.strip()
        if not token:
            continue
        if token.startswith("..."):
            props.append(token[3:].strip())
            continue
        if ":" in token:
            _, alias = token.split(":", 1)
            alias = alias.split("=")[0].strip()
            if alias and alias.isidentifier():
                props.append(alias)
            continue
        name = token.split("=")[0].strip()
        if name and name.isidentifier():
            props.append(name)
    return props


def tsx_passthrough_pattern(name: str) -> str:
    """Match JSX same-name attribute: propName={propName}."""
    escaped = re.escape(name)
    return rf"\b{escaped}\s*=\s*\{{\s*{escaped}\s*\}}"


def detect_passthrough_components_result(
    path: Path,
    *,
    source_files: Iterable[str] | None = None,
    denominator_files: Iterable[str] | None = None,
) -> tuple[list[dict], int]:
    """Detect React components where most props are same-name forwarded to children.

    Returns ``(entries, candidates)``.  ``candidates`` is the measured
    population the rule evaluates: component declarations with at least four
    destructured props in ``denominator_files`` (the zone-scored subset).  It
    is counted before the passthrough/tier gates, so a clean candidate still
    contributes a positive denominator and findings do not change it.
    """
    entries = []
    candidates = 0
    files = list(source_files) if source_files is not None else find_tsx_files(path)
    denominator_set = (
        set(denominator_files) if denominator_files is not None else None
    )
    for filepath in files:
        try:
            p = (
                Path(filepath)
                if Path(filepath).is_absolute()
                else get_project_root() / filepath
            )
            content = p.read_text()
        except (OSError, UnicodeDecodeError) as exc:
            logger.debug(
                "Skipping unreadable TSX file %s in passthrough detection: %s",
                filepath,
                exc,
            )
            continue

        for pattern in _COMPONENT_PATTERNS:
            for match in pattern.finditer(content):
                name = match.group(1)
                destructured = match.group(2)
                props = extract_props(destructured)
                if len(props) < 4:
                    continue
                if denominator_set is None or filepath in denominator_set:
                    candidates += 1

                body = content[match.end() :]
                passthrough, direct = classify_params(
                    props, body, tsx_passthrough_pattern
                )
                if len(passthrough) < 4:
                    continue

                ratio = len(passthrough) / len(props)
                classification = classify_passthrough_tier(len(passthrough), ratio)
                if classification is None:
                    continue
                tier, confidence = classification

                line = content[: match.start()].count("\n") + 1
                entries.append(
                    {
                        "file": filepath,
                        "component": name,
                        "total_props": len(props),
                        "passthrough": len(passthrough),
                        "direct": len(direct),
                        "ratio": round(ratio, 2),
                        "line": line,
                        "tier": tier,
                        "confidence": confidence,
                        "passthrough_props": sorted(passthrough),
                        "direct_props": sorted(direct),
                    }
                )

    return (
        sorted(entries, key=lambda entry: (-entry["passthrough"], -entry["ratio"])),
        candidates,
    )


def detect_passthrough_components(
    path: Path,
    *,
    source_files: Iterable[str] | None = None,
    denominator_files: Iterable[str] | None = None,
) -> list[dict]:
    """Detect React components where most props are same-name forwarded to children."""
    entries, _ = detect_passthrough_components_result(
        path, source_files=source_files, denominator_files=denominator_files
    )
    return entries


__all__ = [
    "detect_passthrough_components",
    "detect_passthrough_components_result",
    "extract_props",
    "extract_ts_components",
    "tsx_passthrough_pattern",
]
