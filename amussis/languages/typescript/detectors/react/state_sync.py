"""React useState/useEffect state-sync anti-pattern detector."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from pathlib import Path

from amussis.base.discovery.paths import get_project_root
from amussis.base.discovery.source import find_tsx_files
from amussis.languages.typescript.detectors.smells.helpers import (
    _strip_ts_comments,
    scan_code,
)

MAX_EFFECT_BODY = 1000
logger = logging.getLogger(__name__)


def detect_state_sync(
    path: Path,
    *,
    source_files: Iterable[str] | None = None,
    denominator_files: Iterable[str] | None = None,
) -> tuple[list[dict], int]:
    """Find useEffect blocks whose only statements are useState setter calls.

    Returns ``(entries, total_effects)`` where ``total_effects`` counts every
    inspected ``useEffect`` occurrence in ``denominator_files`` before setter
    filtering, so the population does not depend on findings.
    """
    entries = []
    total_effects = 0
    files = list(source_files) if source_files is not None else find_tsx_files(path)
    denominator_set = (
        set(denominator_files) if denominator_files is not None else None
    )

    for filepath in files:
        try:
            p = Path(filepath) if Path(filepath).is_absolute() else get_project_root() / filepath
            content = p.read_text()
            lines = content.splitlines()
        except (OSError, UnicodeDecodeError) as exc:
            logger.debug("Skipping unreadable TSX file %s in state-sync pass: %s", filepath, exc)
            continue

        if denominator_set is None or filepath in denominator_set:
            total_effects += len(re.findall(r"useEffect\s*\(", content))
        setters = {m.group(1) for m in re.finditer(r"const\s+\[\w+,\s*(set\w+)\]\s*=\s*useState", content)}
        if not setters:
            continue

        effect_re = re.compile(r"useEffect\s*\(\s*\(\s*\)\s*=>\s*\{")
        for match in effect_re.finditer(content):
            brace_start = match.end() - 1
            depth = 0
            body_end = None
            for ci, ch, in_s in scan_code(
                content,
                brace_start,
                min(brace_start + MAX_EFFECT_BODY, len(content)),
            ):
                if in_s:
                    continue
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                    if depth == 0:
                        body_end = ci
                        break
            if body_end is None:
                continue

            body = content[brace_start + 1 : body_end]
            body_clean = _strip_ts_comments(body).strip()
            if not body_clean:
                continue

            statements = [
                s.strip().rstrip(";")
                for s in re.split(r"[;\n]", body_clean)
                if s.strip()
            ]
            if not statements:
                continue

            matched_setters = set()
            all_setters = True
            for stmt in statements:
                found = False
                for setter in setters:
                    if stmt.startswith(setter + "("):
                        found = True
                        matched_setters.add(setter)
                        break
                if not found:
                    all_setters = False
                    break

            if all_setters and matched_setters:
                line_no = content[: match.start()].count("\n") + 1
                entries.append(
                    {
                        "file": filepath,
                        "line": line_no,
                        "setters": sorted(matched_setters),
                        "content": lines[line_no - 1].strip()[:100] if line_no <= len(lines) else "",
                    }
                )

    return entries, total_effects


__all__ = ["MAX_EFFECT_BODY", "detect_state_sync"]
