"""React custom-hook return-shape and boolean-state detectors."""

from __future__ import annotations

import logging
import re
from pathlib import Path

from amussis.base.discovery.paths import get_project_root
from amussis.base.discovery.source import find_tsx_files
from amussis.languages.typescript.detectors.smells.helpers import scan_code

MAX_FUNC_SCAN = 2000
logger = logging.getLogger(__name__)


def _read_tsx_file(filepath: str, phase: str) -> str | None:
    try:
        p = Path(filepath) if Path(filepath).is_absolute() else get_project_root() / filepath
        return p.read_text()
    except (OSError, UnicodeDecodeError) as exc:
        logger.debug(
            "Skipping unreadable TSX file %s in %s pass: %s", filepath, phase, exc
        )
        return None


def _find_hook_brace_line(lines: list[str], hook_start: int) -> int | None:
    for idx in range(hook_start, min(hook_start + 5, len(lines))):
        if "{" in lines[idx]:
            return idx
    return None


def _scan_line_braces(
    line: str, depth: int, found_open: bool
) -> tuple[int, bool, bool]:
    for _, ch, in_s in scan_code(line):
        if in_s:
            continue
        if ch == "{":
            depth += 1
            found_open = True
        elif ch == "}":
            depth -= 1
            if found_open and depth == 0:
                return depth, found_open, True
    return depth, found_open, False


def _find_hook_end_line(lines: list[str], brace_line: int) -> int | None:
    depth = 0
    found_open = False
    for line_idx in range(brace_line, min(brace_line + MAX_FUNC_SCAN, len(lines))):
        depth, found_open, closed = _scan_line_braces(
            lines[line_idx], depth, found_open
        )
        if closed:
            return line_idx
    return None


def detect_hook_return_bloat(path: Path) -> tuple[list[dict], int]:
    """Find custom hooks returning objects with too many fields (>12)."""
    entries = []
    total_hooks = 0
    hook_re = re.compile(r"(?:export\s+)?(?:function|const)\s+(use[A-Z]\w*)")

    for filepath in find_tsx_files(path):
        content = _read_tsx_file(filepath, "hook-bloat")
        if content is None:
            continue
        lines = content.splitlines()

        for match in hook_re.finditer(content):
            hook_name = match.group(1)
            total_hooks += 1
            hook_start = content[: match.start()].count("\n")

            brace_line = _find_hook_brace_line(lines, hook_start)
            if brace_line is None:
                continue
            func_end = _find_hook_end_line(lines, brace_line)
            if func_end is None:
                continue

            func_body = "\n".join(lines[brace_line : func_end + 1])
            field_count = _count_return_fields(func_body)
            if field_count is not None and field_count > 12:
                entries.append(
                    {
                        "file": filepath,
                        "line": hook_start + 1,
                        "hook": hook_name,
                        "field_count": field_count,
                    }
                )

    return sorted(entries, key=lambda e: -e["field_count"]), total_hooks


def _brace_depth_delta(line: str) -> int:
    delta = 0
    for _, ch, in_s in scan_code(line):
        if in_s:
            continue
        if ch == "{":
            delta += 1
        elif ch == "}":
            delta -= 1
    return delta


def _return_positions(lines: list[str]) -> list[int]:
    depth = 0
    positions: list[int] = []
    for i, line in enumerate(lines):
        pre_depth = depth
        depth += _brace_depth_delta(line)
        stripped = line.strip()
        if pre_depth == 1 and stripped.startswith("return") and "{" in stripped:
            positions.append(i)
    return positions


def _closed_object(started: bool, depth: int) -> bool:
    return started and depth == 0


def _is_top_level_comma(ch: str, depth: int) -> bool:
    return ch == "," and depth == 1


def _count_object_commas(ret_text: str, brace_start: int) -> int:
    obj_depth = 0
    field_count = 0
    started = False
    for _, ch, in_s in scan_code(ret_text, brace_start):
        if in_s:
            continue
        if ch == "{":
            obj_depth += 1
            started = True
        elif ch == "}":
            obj_depth -= 1
            if _closed_object(started, obj_depth):
                break
        elif _is_top_level_comma(ch, obj_depth):
            field_count += 1
    return field_count


def _object_content_has_text(ret_text: str, brace_start: int) -> bool:
    obj_content: list[str] = []
    depth = 0
    for ch in ret_text[brace_start:]:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                break
        elif depth == 1:
            obj_content.append(ch)
    return bool("".join(obj_content).strip())


def _count_return_fields(func_body: str) -> int | None:
    """Count fields in the last top-level ``return { ... }`` object."""
    lines = func_body.splitlines()
    return_positions = _return_positions(lines)
    if not return_positions:
        return None

    ret_text = "\n".join(lines[return_positions[-1] :])
    brace_start = ret_text.find("{")
    if brace_start == -1:
        return None

    field_count = _count_object_commas(ret_text, brace_start)
    if field_count > 0:
        return field_count + 1
    if _object_content_has_text(ret_text, brace_start):
        return 1
    return 0


def _setter_prefix(setter: str) -> str | None:
    bare = setter[3:]
    for k in range(2, len(bare)):
        if bare[k].isupper():
            return "set" + bare[:k]
    return None


def _group_states_by_prefix(states: list[tuple]) -> dict[str, list[tuple]]:
    prefixes: dict[str, list[tuple]] = {}
    for state_name, setter, line in states:
        prefix = _setter_prefix(setter)
        if prefix is not None:
            prefixes.setdefault(prefix, []).append((state_name, setter, line))
    return prefixes


def _qualifying_prefix(
    prefixes: dict[str, list[tuple]],
) -> tuple[str, list[tuple]] | None:
    for prefix, group in prefixes.items():
        if len(group) >= 3:
            return prefix, group
    return None


def _state_entry(filepath: str, group: list[tuple], prefix: str) -> dict:
    return {
        "file": filepath,
        "line": group[0][2],
        "count": len(group),
        "setters": [g[1] for g in group],
        "states": [g[0] for g in group],
        "prefix": prefix,
    }


def _mixed_state_entry(filepath: str, states: list[tuple]) -> dict:
    return {
        "file": filepath,
        "line": states[0][2],
        "count": len(states),
        "setters": [s[1] for s in states],
        "states": [s[0] for s in states],
        "prefix": "(mixed)",
    }


def detect_boolean_state_explosion(path: Path) -> tuple[list[dict], int]:
    """Find components with 3+ boolean useState hooks suggesting state explosion."""
    entries = []
    total_components = 0
    bool_state_re = re.compile(
        r"const\s+\[(\w+),\s*(set\w+)\]\s*=\s*useState(?:<boolean>)?\s*\(\s*false\s*\)"
    )

    for filepath in find_tsx_files(path):
        content = _read_tsx_file(filepath, "boolean-state")
        if content is None:
            continue

        matches = list(bool_state_re.finditer(content))
        if len(matches) < 3:
            continue

        total_components += 1
        states = [
            (m.group(1), m.group(2), content[: m.start()].count("\n") + 1)
            for m in matches
        ]

        qualifying = _qualifying_prefix(_group_states_by_prefix(states))
        if qualifying is not None:
            prefix, group = qualifying
            entries.append(_state_entry(filepath, group, prefix))
        elif len(states) >= 4 and not any(e["file"] == filepath for e in entries):
            entries.append(_mixed_state_entry(filepath, states))

    return sorted(entries, key=lambda e: -e["count"]), total_components


__all__ = [
    "MAX_FUNC_SCAN",
    "_count_return_fields",
    "detect_boolean_state_explosion",
    "detect_hook_return_bloat",
]
