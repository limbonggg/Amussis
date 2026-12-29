"""Leaf Rust text primitives: comment stripping and string masking.

Split out of ``support_text`` so ``_source_cache`` can depend on these
pure functions without forming a runtime cycle back into ``support_text``
(which lazily delegates its shared views to ``_source_cache``). Imports
stdlib only.
"""

from __future__ import annotations

from collections.abc import Sequence

_HEX_DIGITS = "0123456789abcdefABCDEF"
_LITERAL_START_CHARS = frozenset({"'", '"', "b", "r"})


def strip_rust_comments(content: str, *, preserve_lines: bool = False) -> str:
    """Strip Rust line/block comments while preserving literals best-effort."""
    return _strip_rust_comments_impl(content, preserve_lines=preserve_lines)


def _strip_rust_comments_impl(text: str, *, preserve_lines: bool) -> str:
    """Strip Rust comments without treating Markdown backticks as string delimiters."""
    result: list[str] = []
    length = len(text)
    i = 0
    in_str: str | None = None
    while i < length:
        if in_str is not None:
            i, in_str = _copy_string_char(text, i, result, in_str)
            continue
        opened = _copy_literal_opening(text, i, result)
        if opened is not None:
            i, in_str = opened
            continue
        comment_end = _consume_comment(text, i, result, preserve_lines)
        if comment_end is not None:
            i = comment_end
            continue
        result.append(text[i])
        i += 1
    return "".join(result)


def _copy_string_char(
    text: str, i: int, result: list[str], delimiter: str
) -> tuple[int, str | None]:
    """Copy one character inside a string, honoring backslash escapes."""
    ch = text[i]
    if ch == "\\" and i + 1 < len(text):
        result.append(text[i : i + 2])
        return i + 2, delimiter
    result.append(ch)
    if ch == delimiter:
        return i + 1, None
    return i + 1, delimiter


def _copy_literal_opening(
    text: str, i: int, result: list[str]
) -> tuple[int, str | None] | None:
    """Copy a char literal or string opener, or return ``None`` if neither."""
    ch = text[i]
    if ch == '"':
        result.append(ch)
        return i + 1, ch
    if ch != "'":
        return None
    char_end = _char_literal_end(text, i)
    if char_end is None:
        return None
    result.append(text[i:char_end])
    return char_end, None


def _consume_comment(
    text: str, start: int, result: list[str], preserve_lines: bool
) -> int | None:
    """Consume a line or block comment at ``start``, returning the next index."""
    if text.startswith("//", start):
        return _consume_line_comment(text, start, result, preserve_lines)
    if text.startswith("/*", start):
        return _consume_block_comment(text, start, result, preserve_lines)
    return None


def _consume_line_comment(
    text: str, start: int, result: list[str], preserve_lines: bool
) -> int:
    length = len(text)
    i = start
    while i < length and text[i] != "\n":
        if preserve_lines:
            result.append(" ")
        i += 1
    return i


def _consume_block_comment(
    text: str, start: int, result: list[str], preserve_lines: bool
) -> int:
    if preserve_lines:
        result.extend((" ", " "))
    length = len(text)
    i = start + 2
    while i < length:
        if text.startswith("*/", i):
            if preserve_lines:
                result.extend((" ", " "))
            return i + 2
        if preserve_lines:
            _append_preserved_comment_char(text, i, result)
        i += 1
    return i


def _append_preserved_comment_char(text: str, index: int, result: list[str]) -> None:
    result.append("\n" if text[index] == "\n" else " ")


def mask_rust_string_literals_preserve_lines(content: str) -> str:
    """Replace string/char literal contents with spaces, preserving newlines."""
    chars = list(content)
    result = chars[:]
    length = len(chars)
    i = 0
    in_normal_string = False
    raw_hash_count: int | None = None
    while i < length:
        if raw_hash_count is not None:
            i, raw_hash_count = _advance_raw_string(
                chars, result, i, raw_hash_count
            )
            continue
        if in_normal_string:
            i, in_normal_string = _advance_normal_string(chars, result, i, length)
            continue
        ch = chars[i]
        if ch in _LITERAL_START_CHARS:
            opened = _mask_literal_start(chars, result, i, length)
            if opened is not None:
                i, in_normal_string, raw_hash_count = opened
                continue
        i += 1
    return "".join(result)


def _advance_raw_string(
    chars: Sequence[str],
    result: list[str],
    i: int,
    hash_count: int,
) -> tuple[int, int | None]:
    ch = chars[i]
    if ch == '"':
        if hash_count == 0:
            result[i] = " "
            return i + 1, None
        hashes = "#" * hash_count
        if "".join(chars[i + 1 : i + 1 + hash_count]) == hashes:
            _mask_range(chars, result, i, i + 1 + hash_count)
            return i + 1 + hash_count, None
    result[i] = "\n" if ch == "\n" else " "
    return i + 1, hash_count


def _advance_normal_string(
    chars: Sequence[str], result: list[str], i: int, length: int
) -> tuple[int, bool]:
    ch = chars[i]
    if ch == "\\" and i + 1 < length:
        result[i] = " "
        result[i + 1] = "\n" if chars[i + 1] == "\n" else " "
        return i + 2, True
    result[i] = "\n" if ch == "\n" else " "
    return i + 1, ch != '"'


def _mask_literal_start(
    chars: list[str], result: list[str], i: int, length: int
) -> tuple[int, bool, int | None] | None:
    """Mask a literal opening at ``i`` and return the next lexer state."""
    ch = chars[i]
    if ch == '"':
        result[i] = " "
        return i + 1, True, None
    if ch == "'":
        return _mask_char_literal(chars, result, i, i)
    if ch == "b":
        return _mask_b_prefixed_literal(chars, result, i, length)
    if ch == "r":
        raw_prefix = _mask_raw_string_prefix(chars, result, i)
        if raw_prefix is not None:
            next_i, hash_count = raw_prefix
            return next_i, False, hash_count
    return None


def _mask_b_prefixed_literal(
    chars: list[str], result: list[str], i: int, length: int
) -> tuple[int, bool, int | None] | None:
    if i + 1 < length and chars[i + 1] == "'":
        return _mask_char_literal(chars, result, i, i + 1)
    raw_prefix = _mask_raw_string_prefix(chars, result, i)
    if raw_prefix is not None:
        next_i, hash_count = raw_prefix
        return next_i, False, hash_count
    if i + 1 < length and chars[i + 1] == '"':
        result[i] = " "
        result[i + 1] = " "
        return i + 2, True, None
    return None


def _mask_char_literal(
    chars: Sequence[str], result: list[str], start: int, quote_index: int
) -> tuple[int, bool, int | None] | None:
    char_end = _char_literal_end(chars, quote_index)
    if char_end is None:
        return None
    _mask_range(chars, result, start, char_end)
    return char_end, False, None


def _mask_raw_string_prefix(
    chars: list[str], result: list[str], i: int
) -> tuple[int, int] | None:
    raw_prefix = _raw_string_prefix_length(chars, i)
    if raw_prefix is None:
        return None
    prefix_len, hash_count = raw_prefix
    _mask_range(chars, result, i, i + prefix_len)
    return i + prefix_len, hash_count


def _mask_range(
    chars: Sequence[str], result: list[str], start: int, end: int
) -> None:
    for j in range(start, end):
        result[j] = "\n" if chars[j] == "\n" else " "


def _char_literal_end(chars: Sequence[str], start: int) -> int | None:
    """Return the index just past a char literal starting at ``start``.

    ``start`` must point at the opening ``'``. Returns ``None`` when the
    quote does not open a char literal (for example a lifetime such as
    ``'a``), so callers can leave lifetimes untouched. Handles escapes
    including ``\\'``, ``\\xNN``, and ``\\u{...}``.
    """
    length = len(chars)
    i = start + 1
    if i >= length:
        return None
    if chars[i] == "\\":
        return _escaped_char_end(chars, i)
    if chars[i] in ("'", "\n"):
        return None
    if i + 1 >= length or chars[i + 1] != "'":
        return None
    return i + 2


def _escaped_char_end(chars: Sequence[str], backslash: int) -> int | None:
    length = len(chars)
    if backslash + 1 >= length:
        return None
    escape = chars[backslash + 1]
    if escape == "u":
        return _unicode_escape_end(chars, backslash)
    if escape == "x":
        return _hex_escape_end(chars, backslash)
    return _simple_escape_end(chars, backslash)


def _unicode_escape_body_start(
    chars: Sequence[str], backslash: int, length: int
) -> int | None:
    if backslash + 2 >= length or chars[backslash + 2] != "{":
        return None
    return backslash + 3


def _unicode_escape_close(
    chars: Sequence[str], body_start: int, length: int
) -> int | None:
    j = body_start
    while j < length and chars[j] != "}":
        if chars[j] not in _HEX_DIGITS:
            return None
        j += 1
    if j >= length or j == body_start:
        return None
    return j


def _unicode_escape_end(chars: Sequence[str], backslash: int) -> int | None:
    length = len(chars)
    body_start = _unicode_escape_body_start(chars, backslash, length)
    if body_start is None:
        return None
    closing_brace = _unicode_escape_close(chars, body_start, length)
    if closing_brace is None:
        return None
    closing = closing_brace + 1
    if closing >= length or chars[closing] != "'":
        return None
    return closing_brace + 2


def _hex_escape_end(chars: Sequence[str], backslash: int) -> int | None:
    length = len(chars)
    if backslash + 3 >= length:
        return None
    if (
        chars[backslash + 2] not in _HEX_DIGITS
        or chars[backslash + 3] not in _HEX_DIGITS
    ):
        return None
    closing = backslash + 4
    if closing < length and chars[closing] == "'":
        return backslash + 5
    return None


def _simple_escape_end(chars: Sequence[str], backslash: int) -> int | None:
    closing = backslash + 2
    if closing < len(chars) and chars[closing] == "'":
        return backslash + 3
    return None


def _raw_string_prefix_length(chars: list[str], index: int) -> tuple[int, int] | None:
    """Return (prefix_length, hash_count) for raw string prefixes at index."""
    length = len(chars)
    j = index
    if chars[j] == "b":
        j += 1
        if j >= length:
            return None
    if chars[j] != "r":
        return None
    j += 1
    hash_count = 0
    while j < length and chars[j] == "#":
        hash_count += 1
        j += 1
    if j >= length or chars[j] != '"':
        return None
    return (j - index + 1, hash_count)
