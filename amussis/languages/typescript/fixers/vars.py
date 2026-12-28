"""Unused vars fixer: removes unused names from destructuring patterns + standalone vars."""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path
from typing import NamedTuple

from amussis.languages._framework.base.types import FixResult
from amussis.languages.typescript.fixers.fixer_io import apply_fixer
from amussis.languages.typescript.fixers.initializer import (
    InitializerDisposition,
    as_expression_statement,
    classify_initializer,
)
from amussis.languages.typescript.fixers.syntax_scan import (
    BracelessControlIndex,
    collapse_blank_lines,
)

_REST_ELEMENT_RE = re.compile(r"\.\.\.\w+")
_DIRECT_VAR_RE = re.compile(r"\s*(?:const|let|var)\s+(\w+)\s*=")


class _EntryAction(NamedTuple):
    """Result of analysing a single unused-var entry."""

    lines_to_remove: frozenset[int]
    inline_removals: dict[int, set[str]]
    removed_name: str | None
    skip_reason: str | None
    rewrite: tuple[int, int] | None = None


def _try_direct_var_removal(
    line_idx: int,
    name: str,
    *,
    lines: list[str],
    control_index: BracelessControlIndex,
) -> _EntryAction | None:
    """Try to remove a standalone variable declaration. Returns None if not applicable."""
    original = lines[line_idx]
    match = _DIRECT_VAR_RE.match(original)
    if match is None:
        return None
    if match.group(1) != name:
        return _EntryAction(frozenset(), {}, None, "other")
    if control_index.is_braceless(line_idx):
        return _EntryAction(
            lines_to_remove=frozenset(),
            inline_removals={},
            removed_name=None,
            skip_reason="standalone_var_kept",
        )
    rhs = original[match.end() :]
    disposition = classify_initializer(rhs)
    if disposition is InitializerDisposition.REMOVABLE:
        return _EntryAction(
            lines_to_remove=frozenset({line_idx}),
            inline_removals={},
            removed_name=name,
            skip_reason=None,
        )
    if disposition is InitializerDisposition.REWRITE_AS_STATEMENT:
        return _EntryAction(
            lines_to_remove=frozenset(),
            inline_removals={},
            removed_name=name,
            skip_reason=None,
            rewrite=(line_idx, match.end()),
        )
    return _EntryAction(
        lines_to_remove=frozenset(),
        inline_removals={},
        removed_name=None,
        skip_reason="standalone_var_kept",
    )


def _destr_member_action(
    lines: list[str], line_idx: int, name: str
) -> _EntryAction:
    destr_start = _find_destr_open_brace(lines, line_idx)
    if destr_start is None:
        return _EntryAction(frozenset(), {}, None, "no_destr_context")
    destr_text = _get_destr_text(lines, destr_start, line_idx + 20)
    if _REST_ELEMENT_RE.search(destr_text):
        return _EntryAction(frozenset(), {}, None, "rest_element")
    return _EntryAction(frozenset({line_idx}), {}, name, None)


def _object_destr_action(
    lines: list[str], line_idx: int, name: str
) -> _EntryAction:
    destr_text = _collect_full_statement(lines, line_idx)
    if _REST_ELEMENT_RE.search(destr_text):
        return _EntryAction(frozenset(), {}, None, "rest_element")
    return _EntryAction(frozenset(), {line_idx: {name}}, name, None)


def _is_function_param_line(stripped: str) -> bool:
    return bool(
        re.search(r"(?:function|=>)\s*\(", stripped)
        or re.match(r"\s*\(", stripped)
    )


def _handle_unused_entry(
    entry: dict,
    *,
    lines: list[str],
    control_index: BracelessControlIndex,
) -> _EntryAction:
    """Analyse a single unused-var entry and return the action to take."""
    name = entry["name"]
    line_idx = entry["line"] - 1
    if line_idx < 0 or line_idx >= len(lines):
        return _EntryAction(frozenset(), {}, None, "out_of_range")

    stripped = lines[line_idx].strip()

    if _is_destr_member_line(stripped, name):
        return _destr_member_action(lines, line_idx, name)

    if re.match(r"\s*(?:const|let|var)\s*\{", stripped):
        return _object_destr_action(lines, line_idx, name)

    if re.match(r"\s*(?:const|let|var)\s*\[", stripped):
        return _EntryAction(frozenset(), {}, None, "array_destructuring")
    if _is_function_param_line(stripped):
        return _EntryAction(frozenset(), {}, None, "function_param")

    direct = _try_direct_var_removal(
        line_idx, name, lines=lines, control_index=control_index
    )
    if direct is not None:
        return direct

    return _EntryAction(frozenset(), {}, None, "other")


def _apply_rewrites(lines: list[str], rewrites: dict[int, int]) -> None:
    """Replace declaration lines with bare expression statements."""
    for line_idx, prefix_end in rewrites.items():
        lines[line_idx] = as_expression_statement(lines[line_idx], prefix_end)


def _apply_inline_removals(
    lines: list[str],
    inline_removals: dict[int, set[str]],
) -> None:
    for line_idx, names_to_remove in inline_removals.items():
        new_line = _remove_names_from_destr(lines, line_idx, names_to_remove)
        if new_line is not None:
            lines[line_idx] = new_line


def fix_unused_vars(
    entries: list[dict], *, dry_run: bool = False, path: Path | None = None
) -> FixResult:
    """Remove unused names from destructuring patterns.

    Returns a FixResult with entries and skip_reasons.
    """
    skip_reasons: dict[str, int] = defaultdict(int)

    def _transform(lines: list[str], file_entries: list[dict]):
        control_index = BracelessControlIndex(lines)
        all_lines_to_remove: set[int] = set()
        merged_inline: dict[int, set[str]] = defaultdict(set)
        rewrites: dict[int, int] = {}
        removed_names: list[str] = []
        for entry in file_entries:
            action = _handle_unused_entry(
                entry, lines=lines, control_index=control_index
            )
            all_lines_to_remove |= action.lines_to_remove
            for line_idx, names in action.inline_removals.items():
                merged_inline[line_idx] |= names
            if action.rewrite is not None:
                rewrite_line, prefix_end = action.rewrite
                rewrites[rewrite_line] = prefix_end
            if action.removed_name is not None:
                removed_names.append(action.removed_name)
            if action.skip_reason is not None:
                skip_reasons[action.skip_reason] += 1
        _apply_rewrites(lines, rewrites)
        _apply_inline_removals(lines, merged_inline)
        new_lines = collapse_blank_lines(lines, all_lines_to_remove)
        return new_lines, removed_names

    results = apply_fixer(entries, _transform, dry_run=dry_run)
    return FixResult(entries=results, skip_reasons=dict(skip_reasons))


def _is_destr_member_line(stripped: str, name: str) -> bool:
    """Check if a stripped line is a destructuring member matching `name`."""
    patterns = [
        rf"^(?:type\s+)?{re.escape(name)}\s*[,}}]",
        rf"^(?:type\s+)?{re.escape(name)}\s*=\s*[^,]+[,}}]",
        rf"^(?:type\s+)?{re.escape(name)}\s*:\s*\w+\s*[,}}]",
        rf"^(?:type\s+)?{re.escape(name)}\s*$",
        rf"^(?:type\s+)?{re.escape(name)}\s*=\s*[^,]+\s*$",
        rf"^(?:type\s+)?{re.escape(name)}\s*,",
    ]
    clean = stripped.split("//")[0].strip()
    return any(re.match(p, clean) for p in patterns)


def _should_break_destr_search(stripped: str) -> bool:
    if not stripped or stripped.endswith(",") or "{" in stripped:
        return False
    return "=" not in stripped and "=>" not in stripped and "(" not in stripped


def _find_destr_open_brace(lines: list[str], member_idx: int) -> int | None:
    """Walk backwards from a member line to find the opening { of a destructuring."""
    for idx in range(member_idx - 1, max(member_idx - 30, -1), -1):
        stripped = lines[idx].strip()
        if "{" in stripped:
            return idx
        if _should_break_destr_search(stripped):
            break
    return None


def _brace_depth_step(ch: str, depth: int) -> int:
    if ch == "{":
        return depth + 1
    if ch == "}":
        return depth - 1
    return depth


def _get_destr_text(lines: list[str], start: int, max_end: int) -> str:
    """Get the text of a destructuring block from start to closing }."""
    text = ""
    depth = 0
    for idx in range(start, min(max_end, len(lines))):
        text += lines[idx]
        for ch in lines[idx]:
            depth = _brace_depth_step(ch, depth)
            if ch == "}" and depth <= 0:
                return text
    return text


def _collect_full_statement(lines: list[str], start: int) -> str:
    """Collect a potentially multi-line statement starting at start."""
    text = ""
    for idx in range(start, min(start + 20, len(lines))):
        text += lines[idx]
        if ";" in lines[idx] or (idx > start and "}" in lines[idx]):
            break
    return text


def _has_unsafe_destr_inner(inner: str) -> bool:
    # Guard: the member split below is comma-naive — nested calls and
    # quoted strings inside a default value would shatter into members
    # and corrupt the line (invalid syntax written back to the repo).
    return "(" in inner or '"' in inner or "'" in inner


def _destr_member_name(member: str) -> str:
    member_name = member.split(":")[0].split("=")[0].strip()
    if member_name.startswith("type "):
        member_name = member_name[5:].strip()
    return member_name


def _remaining_destr_members(
    members: list[str], names: set[str]
) -> list[str]:
    remaining = []
    for member in members:
        member_name = _destr_member_name(member)
        if member_name.startswith("..."):
            remaining.append(member)
            continue
        if member_name in names:
            continue
        remaining.append(member)
    return remaining


def _remove_names_from_destr(
    lines: list[str], line_idx: int, names: set[str]
) -> str | None:
    """Remove specific names from a single-line object destructuring.

    Returns None if we can't safely parse/modify.
    """
    line = lines[line_idx]
    brace_match = re.search(r"\{([^}]*)\}", line)
    if not brace_match:
        return None

    inner = brace_match.group(1)
    if _has_unsafe_destr_inner(inner):
        return None
    members = [m.strip() for m in inner.split(",") if m.strip()]
    remaining = _remaining_destr_members(members, names)

    if not remaining:
        return None

    new_inner = ", ".join(remaining)
    before = line[: brace_match.start()]
    after = line[brace_match.end() :]
    return f"{before}{{ {new_inner} }}{after}"
