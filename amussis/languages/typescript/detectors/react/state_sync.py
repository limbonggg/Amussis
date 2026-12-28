"""React useState/useEffect state-sync anti-pattern detector."""

from __future__ import annotations

import logging
import re
from pathlib import Path

from amussis.base.discovery.paths import get_project_root
from amussis.base.discovery.source import find_tsx_files
from amussis.languages.typescript.detectors.smells.helpers import (
    _strip_ts_comments,
    scan_code,
)

MAX_EFFECT_BODY = 1000
logger = logging.getLogger(__name__)

_USE_STATE_SETTER_RE = re.compile(r"const\s+\[\w+,\s*(set\w+)\]\s*=\s*useState")
_USE_EFFECT_CALL_RE = re.compile(r"useEffect\s*\(")
_EFFECT_BODY_RE = re.compile(r"useEffect\s*\(\s*\(\s*\)\s*=>\s*\{")


def _read_tsx_file(filepath: str) -> tuple[str, list[str]] | None:
    try:
        p = Path(filepath) if Path(filepath).is_absolute() else get_project_root() / filepath
        content = p.read_text()
    except (OSError, UnicodeDecodeError) as exc:
        logger.debug("Skipping unreadable TSX file %s in state-sync pass: %s", filepath, exc)
        return None
    return content, content.splitlines()


def _extract_effect_body(content: str, match: re.Match[str]) -> str | None:
    brace_start = match.end() - 1
    depth = 0
    for ci, ch, in_s in scan_code(
        content,
        brace_start,
        min(brace_start + MAX_EFFECT_BODY, len(content)),
    ):
        if in_s:
            continue
        if ch == "{":
            depth += 1
            continue
        if ch != "}":
            continue
        depth -= 1
        if depth == 0:
            return content[brace_start + 1 : ci]
    return None


def _split_body_statements(body_clean: str) -> list[str]:
    return [
        s.strip().rstrip(";")
        for s in re.split(r"[;\n]", body_clean)
        if s.strip()
    ]


def _statement_calls_setter(
    stmt: str, setters: set[str], matched: set[str]
) -> bool:
    for setter in setters:
        if stmt.startswith(setter + "("):
            matched.add(setter)
            return True
    return False


def _matched_setters(statements: list[str], setters: set[str]) -> set[str] | None:
    matched: set[str] = set()
    for stmt in statements:
        if not _statement_calls_setter(stmt, setters, matched):
            return None
    return matched


def _effect_entry(
    content: str,
    lines: list[str],
    filepath: str,
    match: re.Match[str],
    setters: set[str],
) -> dict | None:
    body = _extract_effect_body(content, match)
    if body is None:
        return None
    body_clean = _strip_ts_comments(body).strip()
    if not body_clean:
        return None
    statements = _split_body_statements(body_clean)
    if not statements:
        return None
    matched_setters = _matched_setters(statements, setters)
    if not matched_setters:
        return None
    line_no = content[: match.start()].count("\n") + 1
    return {
        "file": filepath,
        "line": line_no,
        "setters": sorted(matched_setters),
        "content": lines[line_no - 1].strip()[:100] if line_no <= len(lines) else "",
    }


def _scan_tsx_file(filepath: str) -> tuple[list[dict], int]:
    loaded = _read_tsx_file(filepath)
    if loaded is None:
        return [], 0
    content, lines = loaded
    setters = {m.group(1) for m in _USE_STATE_SETTER_RE.finditer(content)}
    if not setters:
        return [], 0
    total_effects = len(_USE_EFFECT_CALL_RE.findall(content))
    entries = []
    for match in _EFFECT_BODY_RE.finditer(content):
        entry = _effect_entry(content, lines, filepath, match, setters)
        if entry is not None:
            entries.append(entry)
    return entries, total_effects


def detect_state_sync(path: Path) -> tuple[list[dict], int]:
    """Find useEffect blocks whose only statements are useState setter calls."""
    entries = []
    total_effects = 0
    for filepath in find_tsx_files(path):
        file_entries, file_effects = _scan_tsx_file(filepath)
        entries.extend(file_entries)
        total_effects += file_effects
    return entries, total_effects


__all__ = ["MAX_EFFECT_BODY", "detect_state_sync"]
