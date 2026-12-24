"""Debug log fixer: removes tagged console.log lines and cleans up aftermath."""

from __future__ import annotations

import re
import sys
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
from amussis.languages.typescript.fixers.logs_context import (
    is_logger_wrapper_context,
)
from amussis.languages.typescript.fixers.syntax_scan import (
    BracelessControlIndex,
    LITERAL_SENTINEL,
    collapse_blank_lines,
    find_balanced_end,
    mask_code,
)


_ASSIGN_IN_ARGS_RE = re.compile(r"(?<![=!<>])=(?![=>])")
_ASI_SAFE_SUFFIXES = (";", "{", "}")
_ASI_HAZARD_PREFIXES = ("(", "[", "`", "+", "-", "/")


def _masked_lines(lines: list[str]) -> list[str]:
    """Mask comments/literals once so line classification stays aligned."""
    return mask_code("".join(lines)).text.splitlines(keepends=True)


def _strip_masked_comment_tail(masked_line: str) -> str:
    """Drop stray ``*/`` comment tails left at the start of a masked line."""
    rest = masked_line.lstrip()
    while rest.startswith("*") and "*/" in rest:
        rest = rest[rest.find("*/") + 2 :].lstrip()
    return rest


def _is_comment_only_line(masked_line: str) -> bool:
    """True when a masked line has no code (blank or comments only)."""
    return _strip_masked_comment_tail(masked_line) == ""


def _first_code_char(line: str, masked_line: str) -> str | None:
    """Return the first code character on a line, skipping leading comments."""
    masked = _strip_masked_comment_tail(masked_line)
    if not masked:
        return None
    if not masked.startswith(LITERAL_SENTINEL):
        return masked[0]
    rest = line.lstrip()
    while rest:
        if rest.startswith("//"):
            return None
        if rest.startswith("/*"):
            close = rest.find("*/", 2)
            if close == -1:
                return None
            rest = rest[close + 2 :].lstrip()
            continue
        if rest.startswith("*"):
            close = rest.find("*/")
            if close == -1:
                return None
            rest = rest[close + 2 :].lstrip()
            continue
        char = rest[0]
        if char in "'\"`/":
            return char
        close = rest.find("*/")
        if close == -1:
            return char
        rest = rest[close + 2 :].lstrip()
    return None


def _remaining_neighbors(
    masked_lines: list[str], removed: set[int], start: int, end: int
) -> tuple[int | None, int | None]:
    """Return nearest remaining previous/next code line indices."""
    previous: int | None = None
    for idx in range(start - 1, -1, -1):
        if idx in removed or _is_comment_only_line(masked_lines[idx]):
            continue
        previous = idx
        break
    following: int | None = None
    for idx in range(end + 1, len(masked_lines)):
        if idx in removed or _is_comment_only_line(masked_lines[idx]):
            continue
        following = idx
        break
    return previous, following


def _joins_across_asi(
    lines: list[str],
    masked_lines: list[str],
    previous_idx: int | None,
    following_idx: int | None,
) -> bool:
    """True when removal would join lines that trigger ASI continuation."""
    if previous_idx is None or following_idx is None:
        return False
    if lines[previous_idx].rstrip().endswith(_ASI_SAFE_SUFFIXES):
        return False
    first = _first_code_char(lines[following_idx], masked_lines[following_idx])
    return first is not None and first in _ASI_HAZARD_PREFIXES


def fix_debug_logs(
    entries: list[dict], *, dry_run: bool = False, path: Path | None = None
) -> FixResult:
    """Remove tagged console.log lines and clean up aftermath (dead vars, empty blocks)."""
    entries_by_file: dict[str, list[dict]] = {}
    for entry in entries:
        entries_by_file.setdefault(entry["file"], []).append(entry)

    def _transform(lines: list[str], file_entries: list[dict]):
        control_index = BracelessControlIndex(lines)
        masked_lines = _masked_lines(lines)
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
            end = find_balanced_end(lines, start, track="parens")
            if end is None:
                print(
                    colorize(
                        (
                            f"  Warn: skipping {rel(entry['file'])}:{entry['line']} "
                            "— could not find statement end"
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
            previous_idx, following_idx = _remaining_neighbors(
                masked_lines, prospective, start, end
            )
            if _joins_across_asi(
                lines, masked_lines, previous_idx, following_idx
            ):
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
            lines, lines_to_remove, control_index=control_index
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
