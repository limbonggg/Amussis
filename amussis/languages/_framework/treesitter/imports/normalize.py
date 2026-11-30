"""AST-aware body normalization for tree-sitter extracted functions."""

from __future__ import annotations

import re
from functools import lru_cache
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from amussis.languages._framework.treesitter import TreeSitterLangSpec

@lru_cache(maxsize=256)
def _get_log_patterns(patterns: tuple[str, ...]) -> tuple[re.Pattern[str], ...]:
    """Compile log patterns once per unique frozen pattern tuple."""
    return tuple(re.compile(p) for p in patterns)


def _collect_comment_ranges(node, comment_types: frozenset[str]) -> list[tuple[int, int]]:
    """Walk the AST and collect byte ranges of all comment nodes."""
    ranges: list[tuple[int, int]] = []
    stack = [node]
    while stack:
        n = stack.pop()
        if n.type in comment_types:
            ranges.append((n.start_byte, n.end_byte))
        else:
            for i in range(n.child_count - 1, -1, -1):
                stack.append(n.children[i])
    return ranges


def _remove_byte_ranges(source: bytes, ranges: list[tuple[int, int]]) -> str:
    """Remove byte ranges from source, replacing with whitespace to preserve line structure."""
    if not ranges:
        return source.decode("utf-8", errors="replace")

    ranges.sort()
    parts: list[bytes] = []
    pos = 0
    for start, end in ranges:
        if start > pos:
            parts.append(source[pos:start])
        chunk = source[start:end]
        replacement = bytes(0x0A if b == 0x0A else 0x20 for b in chunk)
        parts.append(replacement)
        pos = end
    if pos < len(source):
        parts.append(source[pos:])
    return b"".join(parts).decode("utf-8", errors="replace")


def normalize_body(
    source_bytes: bytes,
    func_node,
    spec: TreeSitterLangSpec,
) -> str:
    """Strip comments, blank lines, and log lines from a function body using AST ranges.

    Returns the normalized text suitable for duplicate detection hashing.
    """
    comment_ranges = _collect_comment_ranges(func_node, spec.comment_node_types)

    func_source = source_bytes[func_node.start_byte : func_node.end_byte]
    offset = func_node.start_byte
    relative_ranges = [(s - offset, e - offset) for s, e in comment_ranges]
    text = _remove_byte_ranges(func_source, relative_ranges)

    lines = [line for line in text.splitlines() if line.strip()]

    log_res = _get_log_patterns(spec.log_patterns)
    if log_res:
        lines = [line for line in lines if not any(r.search(line) for r in log_res)]

    return "\n".join(lines)


__all__ = ["normalize_body"]
