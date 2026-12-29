"""TSX component extraction and passthrough detection helpers."""

from __future__ import annotations

import logging
import re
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


def _prop_name_from_token(token: str) -> str | None:
    if token.startswith("..."):
        rest = token[3:].strip()
        return rest if rest and rest.isidentifier() else None
    if ":" in token:
        _, alias = token.split(":", 1)
        alias = alias.split("=")[0].strip()
        return alias if alias and alias.isidentifier() else None
    name = token.split("=")[0].strip()
    return name if name and name.isidentifier() else None


def extract_props(destructured: str) -> list[str]:
    """Extract prop names from a destructuring pattern."""
    props: list[str] = []
    cleaned = re.sub(
        r":\s*(?:React\.\w+(?:<[^>]*>)?|\w+(?:<[^>]*>)?(?:\[\])?)", "", destructured
    )
    for raw_token in cleaned.split(","):
        token = raw_token.strip()
        if not token:
            continue
        name = _prop_name_from_token(token)
        if name is not None:
            props.append(name)
    return props


def tsx_passthrough_pattern(name: str) -> str:
    """Match JSX same-name attribute: propName={propName}."""
    escaped = re.escape(name)
    return rf"\b{escaped}\s*=\s*\{{\s*{escaped}\s*\}}"


def _read_tsx_content(filepath: str) -> str | None:
    try:
        p = (
            Path(filepath)
            if Path(filepath).is_absolute()
            else get_project_root() / filepath
        )
        return p.read_text()
    except (OSError, UnicodeDecodeError) as exc:
        logger.debug(
            "Skipping unreadable TSX file %s in passthrough detection: %s",
            filepath,
            exc,
        )
        return None


def _passthrough_entry(
    filepath: str, content: str, match: re.Match[str]
) -> dict | None:
    name = match.group(1)
    destructured = match.group(2)
    props = extract_props(destructured)
    if len(props) < 4:
        return None

    body = content[match.end() :]
    passthrough, direct = classify_params(props, body, tsx_passthrough_pattern)
    if len(passthrough) < 4:
        return None

    ratio = len(passthrough) / len(props)
    classification = classify_passthrough_tier(len(passthrough), ratio)
    if classification is None:
        return None
    tier, confidence = classification

    line = content[: match.start()].count("\n") + 1
    return {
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


def _file_passthrough_entries(filepath: str) -> list[dict]:
    content = _read_tsx_content(filepath)
    if content is None:
        return []
    entries: list[dict] = []
    for pattern in _COMPONENT_PATTERNS:
        for match in pattern.finditer(content):
            entry = _passthrough_entry(filepath, content, match)
            if entry is not None:
                entries.append(entry)
    return entries


def detect_passthrough_components(path: Path) -> list[dict]:
    """Detect React components where most props are same-name forwarded to children."""
    entries: list[dict] = []
    for filepath in find_tsx_files(path):
        entries.extend(_file_passthrough_entries(filepath))
    return sorted(entries, key=lambda entry: (-entry["passthrough"], -entry["ratio"]))


__all__ = [
    "detect_passthrough_components",
    "extract_props",
    "extract_ts_components",
    "tsx_passthrough_pattern",
]
