"""Low-level scanning helpers for shared Rust detector utilities."""

from __future__ import annotations

from amussis.languages.rust import tools as rust_tools


def skip_backward_whitespace(masked: str, cursor: int) -> int:
    """Index of the last non-whitespace character before *cursor* (or -1)."""
    probe = cursor - 1
    while probe >= 0 and masked[probe] in " \t\r\n":
        probe -= 1
    return probe


def balanced_opening_bracket(masked: str, probe: int) -> int:
    """Index of the ``[`` balancing the ``]`` at *probe*, or -1."""
    depth = 0
    idx = probe
    while idx >= 0:
        char = masked[idx]
        if char == "]":
            depth += 1
        elif char == "[":
            depth -= 1
            if depth == 0:
                return idx
        idx -= 1
    return -1


def is_attribute_opener(masked: str, opening: int) -> bool:
    return opening > 0 and masked[opening - 1] == "#"


def attribute_span_ending_at(masked: str, probe: int) -> tuple[int, int] | None:
    opening = balanced_opening_bracket(masked, probe)
    if not is_attribute_opener(masked, opening):
        return None
    return opening - 1, probe + 1


def skip_rust_comment(content: str, cursor: int) -> int | None:
    if content.startswith("//", cursor):
        return rust_tools._line_end(content, cursor)
    if content.startswith("/*", cursor):
        return rust_tools._block_comment_end(content, cursor)
    return None


def skip_rust_literal(content: str, cursor: int, char: str) -> int | None:
    if char == '"':
        return rust_tools._quoted_string_end(content, cursor, '"')
    if char == "'" and rust_tools._looks_like_char_literal_start(content, cursor):
        return rust_tools._quoted_string_end(content, cursor, "'")
    if char == "r" and rust_tools._looks_like_raw_string_start(content, cursor):
        return rust_tools._raw_string_end(content, cursor)
    return None


def skip_rust_opaque(content: str, cursor: int, char: str) -> int | None:
    skipped = skip_rust_comment(content, cursor)
    if skipped is not None:
        return skipped
    return skip_rust_literal(content, cursor, char)


def update_depth(depth: int, char: str, opening: str, closing: str) -> int:
    if char == opening:
        return depth + 1
    if char == closing:
        return max(0, depth - 1)
    return depth


def depths_zero(paren: int, bracket: int, angle: int) -> bool:
    return paren == 0 and bracket == 0 and angle == 0
