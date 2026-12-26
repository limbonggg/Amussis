"""Debug log fixer: removes tagged console.log lines and cleans up aftermath."""

from __future__ import annotations

import re
import sys
from collections.abc import Iterator
from pathlib import Path

from amussis.base.discovery.file_paths import rel
from amussis.base.output.terminal import colorize
from amussis.languages._framework.base.types import FixResult
from amussis.languages.typescript.fixers.fixer_io import apply_fixer
from amussis.languages.typescript.fixers.logs_cleanup import (
    find_dead_log_variables,
    mark_orphaned_comments,
    remove_empty_blocks,
)
from amussis.languages.typescript.fixers.logs_safety import (
    AsiJoinGuard,
    masked_lines as build_masked_lines,
    remaining_neighbors,
)
from amussis.languages.typescript.fixers.logs_context import (
    is_logger_wrapper_context,
)
from amussis.languages.typescript.fixers.syntax_scan import (
    BracelessControlIndex,
    collapse_blank_lines,
)


_ASSIGN_IN_ARGS_RE = re.compile(r"(?<![=!<>])=(?![=>])")
_LOGGER_START_RE = re.compile(r"console\.(?:log|warn|info|debug)\s*\(")
# `:` stays unconditional: object properties, ternary arms and statement
# labels all put a continuation on the next line. Carving out switch labels
# without structural context would misread object keys such as `default:`.
_CONTINUATION_SUFFIXES = frozenset("=+-*/%&|^!~?<>.,:([")
_MAX_LOG_CALL_SCAN_LINES = 80


def _line_group_depths(masked_lines: list[str]) -> list[tuple[int, int]]:
    """Return paren/bracket depths at the start of each masked line."""
    depths: list[tuple[int, int]] = []
    parens = 0
    brackets = 0
    for line in masked_lines:
        depths.append((parens, brackets))
        for char in line:
            if char == "(":
                parens += 1
            elif char == ")":
                parens = max(0, parens - 1)
            elif char == "[":
                brackets += 1
            elif char == "]":
                brackets = max(0, brackets - 1)
    return depths


def _line_continues_expression(masked_lines: list[str], start: int) -> bool:
    """True when the nearest preceding code line ends in a continuation."""
    index = start - 1
    while index >= 0 and not masked_lines[index].strip():
        index -= 1
    if index < 0:
        return False
    previous = masked_lines[index].rstrip()
    if not previous:
        return False
    return previous[-1] in _CONTINUATION_SUFFIXES


def _starts_standalone_statement(
    masked_lines: list[str],
    start: int,
    depths: list[tuple[int, int]],
) -> bool:
    """True when *start* is an in-range top-level statement start."""
    if start < 0 or start >= len(masked_lines):
        return False
    if depths[start] != (0, 0):
        return False
    return not _line_continues_expression(masked_lines, start)


def _logger_open_column(masked_line: str) -> int | None:
    """Return the column of the ``(`` opening a console log call, if any."""
    stripped = masked_line.lstrip()
    match = _LOGGER_START_RE.match(stripped)
    if match is None:
        return None
    return len(masked_line) - len(stripped) + match.end() - 1


def _iter_log_call_parens(
    masked_lines: list[str],
    start: int,
    open_column: int,
) -> Iterator[tuple[int, str, int]]:
    """Yield ``(line, char, column)`` for parentheses in the bounded call span."""
    stop = min(start + _MAX_LOG_CALL_SCAN_LINES, len(masked_lines))
    for line_index in range(start, stop):
        line = masked_lines[line_index]
        begin = open_column if line_index == start else 0
        for column in range(begin, len(line)):
            char = line[column]
            if char in "()":
                yield line_index, char, column


def _accepts_statement_tail(line: str, column: int) -> bool:
    """True when only whitespace or a semicolon follows the closing ``)``."""
    return line[column + 1 :].strip() in {"", ";"}


def _standalone_log_end(
    masked_lines: list[str],
    start: int,
    depths: list[tuple[int, int]],
) -> int | None:
    """Return the closing line when the call is the whole statement."""
    if not _starts_standalone_statement(masked_lines, start, depths):
        return None
    open_column = _logger_open_column(masked_lines[start])
    if open_column is None:
        return None
    depth = 0
    for line_index, char, column in _iter_log_call_parens(
        masked_lines, start, open_column
    ):
        if char == "(":
            depth += 1
            continue
        depth -= 1
        if depth < 0:
            return None
        if depth == 0:
            accepts_tail = _accepts_statement_tail(
                masked_lines[line_index], column
            )
            return line_index if accepts_tail else None
    return None


def fix_debug_logs(
    entries: list[dict], *, dry_run: bool = False, path: Path | None = None
) -> FixResult:
    """Remove tagged console.log lines and clean up aftermath (dead vars, empty blocks)."""
    entries_by_file: dict[str, list[dict]] = {}
    for entry in entries:
        entries_by_file.setdefault(entry["file"], []).append(entry)

    def _transform(lines: list[str], file_entries: list[dict]):
        control_index = BracelessControlIndex(lines)
        masked_lines = build_masked_lines(lines)
        group_depths = _line_group_depths(masked_lines)
        asi_guard = AsiJoinGuard(lines, masked_lines)
        lines_to_remove: set[int] = set()
        for entry in file_entries:
            start = entry["line"] - 1
            if start < 0 or start >= len(lines):
                continue
            if is_logger_wrapper_context(lines, start):
                continue
            # Guard: a log that is the whole body of a braceless
            # control header must not be deleted — the next statement
            # would silently fall under the header.
            if control_index.is_braceless(start):
                print(
                    colorize(
                        (
                            f"  Warn: skipping {rel(entry['file'])}:{entry['line']} "
                            "— it is the body of a braceless control header"
                        ),
                        "yellow",
                    ),
                    file=sys.stderr,
                )
                continue
            end = _standalone_log_end(masked_lines, start, group_depths)
            if end is None:
                print(
                    colorize(
                        (
                            f"  Warn: skipping {rel(entry['file'])}:{entry['line']} "
                            "— log call is not a standalone statement"
                        ),
                        "yellow",
                    ),
                    file=sys.stderr,
                )
                continue
            # Guard: nested calls or assignments inside the removed
            # statement carry side effects that must not be deleted.
            region = "".join(lines[start : end + 1])
            if region.count("(") > 1 or _ASSIGN_IN_ARGS_RE.search(region):
                print(
                    colorize(
                        (
                            f"  Warn: skipping {rel(entry['file'])}:{entry['line']} "
                            "— arguments carry side effects"
                        ),
                        "yellow",
                    ),
                    file=sys.stderr,
                )
                continue
            prospective = set(lines_to_remove)
            prospective.update(range(start, end + 1))
            mark_orphaned_comments(lines, start, prospective)
            previous_idx, following_idx = remaining_neighbors(
                masked_lines, prospective, start, end
            )
            if asi_guard.joins_across_asi(previous_idx, following_idx):
                print(
                    colorize(
                        (
                            f"  Warn: skipping {rel(entry['file'])}:{entry['line']} "
                            "— removing it would join lines and trigger "
                            "automatic semicolon insertion (ASI)"
                        ),
                        "yellow",
                    ),
                    file=sys.stderr,
                )
                continue
            lines_to_remove = prospective

        lines_to_remove |= find_dead_log_variables(
            lines,
            lines_to_remove,
            control_index=control_index,
            masked=masked_lines,
            asi_guard=asi_guard,
        )
        new_lines = collapse_blank_lines(lines, lines_to_remove)
        new_lines = remove_empty_blocks(new_lines)
        tags = sorted(set(entry.get("tag", "") for entry in file_entries))
        return new_lines, tags

    raw_results = apply_fixer(entries, _transform, dry_run=dry_run)
    return FixResult(
        entries=[
            {
                "file": result["file"],
                "removed": result["removed"],
                "tags": result["removed"],
                "lines_removed": result["lines_removed"],
                "log_count": len(entries_by_file.get(result["file"], [])),
            }
            for result in raw_results
        ]
    )


__all__ = ["fix_debug_logs"]
