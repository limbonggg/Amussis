"""Shared line-range removal for TypeScript fixers keyed by issue entries."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from amussis.languages.typescript.fixers.syntax_scan import collapse_blank_lines

FindEndFn = Callable[[list[str], int], int | None]


def _entry_span(
    lines: list[str], entry: dict[str, Any], find_end: FindEndFn
) -> range | None:
    line_idx = entry["line"] - 1
    if line_idx < 0 or line_idx >= len(lines):
        return None
    end = find_end(lines, line_idx)
    if end is None:
        return None
    return range(line_idx, end + 1)


def _leading_comment_index(lines: list[str], line_idx: int) -> int | None:
    if line_idx > 0 and lines[line_idx - 1].strip().startswith("//"):
        return line_idx - 1
    return None


def remove_entry_ranges(
    lines: list[str],
    entries: Sequence[dict[str, Any]],
    find_end: FindEndFn,
    *,
    include_leading_comment: bool = False,
) -> list[str]:
    """Remove each valid entry's range and collapse the remaining blank lines."""
    lines_to_remove: set[int] = set()
    for entry in entries:
        span = _entry_span(lines, entry, find_end)
        if span is None:
            continue
        lines_to_remove.update(span)
        if not include_leading_comment:
            continue
        comment_idx = _leading_comment_index(lines, span.start)
        if comment_idx is not None:
            lines_to_remove.add(comment_idx)
    return collapse_blank_lines(lines, lines_to_remove)


__all__ = ["remove_entry_ranges"]
