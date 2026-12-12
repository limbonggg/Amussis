"""Leaf Rust text primitives: comment stripping and string masking.

Split out of ``support_text`` so ``_source_cache`` can depend on these
pure functions without forming a runtime cycle back into ``support_text``
(which lazily delegates its shared views to ``_source_cache``). Imports
stdlib only.
"""

from __future__ import annotations

from collections.abc import Sequence


def strip_rust_comments(content: str, *, preserve_lines: bool = False) -> str:
    """Strip Rust line/block comments while preserving literals best-effort."""
    return _strip_rust_comments_impl(content, preserve_lines=preserve_lines)


def _strip_rust_comments_impl(text: str, *, preserve_lines: bool) -> str:
    """Strip Rust comments without treating Markdown backticks as string delimiters."""
    result: list[str] = []
    i = 0
    in_str: str | None = None
    while i < len(text):
        ch = text[i]
        if in_str:
            if ch == "\\" and i + 1 < len(text):
                result.append(text[i : i + 2])
                i += 2
                continue
            if ch == in_str:
                in_str = None
            result.append(ch)
            i += 1
            continue


        if ch == "'":
            char_end = _char_literal_end(text, i)
            if char_end is not None:
                result.append(text[i:char_end])
                i = char_end
                continue
        if ch == '"':
            in_str = ch
            result.append(ch)
            i += 1
            continue

        if ch == "/" and i + 1 < len(text):
            next_char = text[i + 1]
            if next_char == "/":
                if preserve_lines:
                    while i < len(text) and text[i] != "\n":
                        result.append(" ")
                        i += 1
                else:
                    while i < len(text) and text[i] != "\n":
                        i += 1
                continue
            if next_char == "*":
                if preserve_lines:
                    result.extend((" ", " "))
                i += 2
                while i < len(text):
                    if text[i] == "*" and i + 1 < len(text) and text[i + 1] == "/":
                        if preserve_lines:
                            result.extend((" ", " "))
                        i += 2
                        break
                    if preserve_lines:
                        result.append("\n" if text[i] == "\n" else " ")
                    i += 1
                continue

        result.append(ch)
        i += 1
    return "".join(result)


def mask_rust_string_literals_preserve_lines(content: str) -> str:
    """Replace string/char literal contents with spaces, preserving newlines."""
    chars = list(content)
    result = chars[:]
    length = len(chars)
    i = 0
    in_normal_string = False
    raw_hash_count: int | None = None
    while i < length:
        ch = chars[i]

        if raw_hash_count is not None:
            if ch == '"':
                if raw_hash_count == 0:
                    result[i] = " "
                    raw_hash_count = None
                    i += 1
                    continue
                hash_count = raw_hash_count
                hashes = "#" * hash_count
                if content.startswith(hashes, i + 1):
                    result[i] = " "
                    for j in range(i + 1, i + 1 + hash_count):
                        result[j] = " "
                    raw_hash_count = None
                    i += 1 + hash_count
                    continue
            result[i] = "\n" if ch == "\n" else " "
            i += 1
            continue

        if in_normal_string:
            if ch == "\\" and i + 1 < length:
                result[i] = " "
                result[i + 1] = "\n" if chars[i + 1] == "\n" else " "
                i += 2
                continue
            result[i] = "\n" if ch == "\n" else " "
            if ch == '"':
                in_normal_string = False
            i += 1
            continue

        if ch == "'":
            char_end = _char_literal_end(chars, i)
            if char_end is not None:
                for j in range(i, char_end):
                    result[j] = "\n" if chars[j] == "\n" else " "
                i = char_end
                continue

        if ch == "b" and i + 1 < length and chars[i + 1] == "'":
            char_end = _char_literal_end(chars, i + 1)
            if char_end is not None:
                for j in range(i, char_end):
                    result[j] = "\n" if chars[j] == "\n" else " "
                i = char_end
                continue

        raw_prefix = _raw_string_prefix_length(chars, i)
        if raw_prefix is not None:
            prefix_len, hashes = raw_prefix
            for j in range(i, i + prefix_len):
                result[j] = " "
            raw_hash_count = hashes
            i += prefix_len
            continue

        if ch == '"':
            result[i] = " "
            in_normal_string = True
            i += 1
            continue

        if ch == "b" and i + 1 < length and chars[i + 1] == '"':
            result[i] = " "
            result[i + 1] = " "
            in_normal_string = True
            i += 2
            continue

        i += 1
    return "".join(result)


def _char_literal_end(chars: Sequence[str], start: int) -> int | None:
    """Return the index just past a char literal starting at ``start``.

    ``start`` must point at the opening ``'``. Returns ``None`` when the
    quote does not open a char literal (for example a lifetime such as
    ``'a``), so callers can leave lifetimes untouched. Handles escapes
    including ``\\'``, ``\\xNN``, and ``\\u{...}``.
    """
    hex_digits = "0123456789abcdefABCDEF"
    length = len(chars)
    i = start + 1
    if i >= length:
        return None
    if chars[i] == "\\":
        if i + 1 >= length:
            return None
        escape = chars[i + 1]
        if escape == "u":
            if i + 2 >= length or chars[i + 2] != "{":
                return None
            j = i + 3
            while j < length and chars[j] != "}":
                if chars[j] not in hex_digits:
                    return None
                j += 1
            if j >= length or j == i + 3:
                return None
            return j + 2 if j + 1 < length and chars[j + 1] == "'" else None
        if escape == "x":
            if i + 3 >= length:
                return None
            if chars[i + 2] not in hex_digits or chars[i + 3] not in hex_digits:
                return None
            return i + 5 if i + 4 < length and chars[i + 4] == "'" else None
        return i + 3 if i + 2 < length and chars[i + 2] == "'" else None
    if chars[i] in ("'", "\n"):
        return None
    return i + 2 if i + 1 < length and chars[i + 1] == "'" else None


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
