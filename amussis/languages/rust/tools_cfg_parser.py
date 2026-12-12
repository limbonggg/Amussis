"""Rust lexer helpers for locating inline `#[cfg(test)]` modules."""

from __future__ import annotations

import re

_INLINE_MOD_RE = re.compile(
    r"(?:pub(?:\s*\([^)]*\))?\s+)?mod\s+(?:r#)?(?:[^\W\d]|_)\w*\s*\{"
)

_INLINE_FN_RE = re.compile(
    r"(?:pub(?:\s*\([^)]*\))?\s+)?(?:const\s+)?(?:async\s+)?(?:unsafe\s+)?"
    r"(?:extern\s+\"[^\"]*\"\s+)?fn\s+(?:r#)?(?:[^\W\d]|_)\w*"
)


def _inline_cfg_test_module_line_ranges(content: str) -> list[tuple[int, int]]:
    """Line ranges of inline `#[cfg(test)]` modules and functions.

    Modules keep the historical name (`mod`-only callers) but function
    items are included: a `#[cfg(test)] fn helper()` in a production
    file is test-only surface, so restriction lints inside it must not
    report as production findings (§4). `#[cfg(any(test, …))]` does
    not require test and stays production-reachable.
    """
    stripped = _strip_comments_preserve_lines(content)
    ranges: list[tuple[int, int]] = []
    cursor = 0
    while True:
        cfg_attr = _find_next_cfg_attribute(stripped, cursor)
        if cfg_attr is None:
            break
        attr_start, attr_end, expression = cfg_attr
        cursor = attr_end
        if not _cfg_expression_requires_test(expression):
            continue

        item = _find_following_cfg_test_item(stripped, attr_end)
        if item is None:
            continue
        item_start, open_brace = item
        close_brace = _find_matching_delimiter(stripped, open_brace, "{", "}")
        if close_brace is None:
            continue
        ranges.append(
            (
                _line_number(stripped, item_start),
                _line_number(stripped, close_brace),
            )
        )
        cursor = close_brace + 1

    return _merge_line_ranges(ranges)


def _find_following_cfg_test_item(content: str, start: int) -> tuple[int, int] | None:
    """Next inline module or function body after a cfg attribute."""
    cursor = start
    while cursor < len(content):
        cursor = _skip_whitespace(content, cursor)
        if cursor >= len(content):
            return None
        if content.startswith("///", cursor) or content.startswith("//!", cursor):
            cursor = _line_end(content, cursor)
            continue
        if content.startswith("#[", cursor):
            attr_end = _find_attribute_end(content, cursor)
            if attr_end is None:
                return None
            cursor = attr_end
            continue

        module_match = _INLINE_MOD_RE.match(content, cursor)
        if module_match is not None:
            open_brace = content.find("{", module_match.start(), module_match.end())
            if open_brace == -1:
                return None
            return module_match.start(), open_brace

        fn_match = _INLINE_FN_RE.match(content, cursor)
        if fn_match is not None:
            open_brace = _find_function_body_brace(content, fn_match.end())
            if open_brace is None:
                return None
            return fn_match.start(), open_brace
        return None
    return None


def _find_function_body_brace(content: str, start: int) -> int | None:
    """First `{` at paren depth zero after a fn signature (body opener).

    Signature generics/tuples contain parens and brackets but no brace
    at depth zero before the body; `where` clauses likewise. A `;`
    before any brace means a declaration without a body (trait fn).
    """
    depth = 0
    cursor = start
    while cursor < len(content):
        char = content[cursor]
        if content.startswith("//", cursor):
            cursor = _line_end(content, cursor)
            continue
        if content.startswith("/*", cursor):
            cursor = _block_comment_end(content, cursor)
            continue
        if char == '"':
            cursor = _quoted_string_end(content, cursor, '"')
            continue
        if char == "'" and _looks_like_char_literal_start(content, cursor):
            cursor = _quoted_string_end(content, cursor, "'")
            continue
        if char == "r" and _looks_like_raw_string_start(content, cursor):
            cursor = _raw_string_end(content, cursor)
            continue
        if char in "([<":
            depth += 1
        elif char in ")]>":
            depth = max(0, depth - 1)
        elif char == "{" and depth == 0:
            return cursor
        elif char == ";" and depth == 0:
            return None
        cursor += 1
    return None


def _find_next_cfg_attribute(content: str, start: int) -> tuple[int, int, str] | None:
    cursor = start
    while True:
        attr_start = content.find("#[", cursor)
        if attr_start == -1:
            return None

        name_start = _skip_whitespace(content, attr_start + 2)
        name, after_name = _parse_identifier(content, name_start)
        if name != "cfg":
            cursor = attr_start + 2
            continue

        after_name = _skip_whitespace(content, after_name)
        if after_name >= len(content) or content[after_name] != "(":
            cursor = attr_start + 2
            continue

        expression_end = _find_matching_delimiter(content, after_name, "(", ")")
        if expression_end is None:
            return None

        expression = content[after_name + 1 : expression_end]
        attr_end = _skip_whitespace(content, expression_end + 1)
        if attr_end >= len(content) or content[attr_end] != "]":
            cursor = attr_start + 2
            continue

        return attr_start, attr_end + 1, expression


def _find_following_inline_module(content: str, start: int) -> tuple[int, int] | None:
    cursor = start
    while cursor < len(content):
        cursor = _skip_whitespace(content, cursor)
        if cursor >= len(content):
            return None
        if content.startswith("///", cursor) or content.startswith("//!", cursor):
            cursor = _line_end(content, cursor)
            continue
        if content.startswith("#[", cursor):
            attr_end = _find_attribute_end(content, cursor)
            if attr_end is None:
                return None
            cursor = attr_end
            continue

        module_match = _INLINE_MOD_RE.match(content, cursor)
        if module_match is None:
            return None
        open_brace = content.find("{", module_match.start(), module_match.end())
        if open_brace == -1:
            return None
        return module_match.start(), open_brace
    return None


def _find_attribute_end(content: str, start: int) -> int | None:
    if not content.startswith("#[", start):
        return None
    depth = 1
    cursor = start + 2
    while cursor < len(content):
        char = content[cursor]
        if content.startswith("//", cursor):
            cursor = _line_end(content, cursor)
            continue
        if content.startswith("/*", cursor):
            cursor = _block_comment_end(content, cursor)
            continue
        if char == '"':
            cursor = _quoted_string_end(content, cursor, '"')
            continue
        if char == "'" and _looks_like_char_literal_start(content, cursor):
            cursor = _quoted_string_end(content, cursor, "'")
            continue
        if char == "r" and _looks_like_raw_string_start(content, cursor):
            cursor = _raw_string_end(content, cursor)
            continue
        if char == "[":
            depth += 1
            cursor += 1
            continue
        elif char == "]":
            depth -= 1
            cursor += 1
            if depth == 0:
                return cursor
            continue
        cursor += 1
    return None


def _cfg_expression_requires_test(expression: str) -> bool:
    requires_test, _ = _parse_cfg_predicate(expression, 0)
    return requires_test


def _parse_cfg_predicate(expression: str, index: int) -> tuple[bool, int]:
    cursor = _skip_whitespace(expression, index)
    name, cursor = _parse_identifier(expression, cursor)
    if name is None:
        return False, cursor

    cursor = _skip_whitespace(expression, cursor)
    if cursor < len(expression) and expression[cursor] == "(":
        close_paren = _find_matching_delimiter(expression, cursor, "(", ")")
        if close_paren is None:
            return False, len(expression)

        args_required: list[bool] = []
        arg_cursor = cursor + 1
        while arg_cursor < close_paren:
            arg_cursor = _skip_whitespace(expression, arg_cursor)
            if arg_cursor >= close_paren:
                break

            arg_required, next_cursor = _parse_cfg_predicate(expression, arg_cursor)
            args_required.append(arg_required)
            if next_cursor <= arg_cursor:
                next_cursor = arg_cursor + 1
            arg_cursor = _skip_whitespace(expression, next_cursor)

            if arg_cursor < close_paren and expression[arg_cursor] == ",":
                arg_cursor += 1
                continue

            while arg_cursor < close_paren and expression[arg_cursor] != ",":
                arg_cursor += 1
            if arg_cursor < close_paren and expression[arg_cursor] == ",":
                arg_cursor += 1

        next_index = close_paren + 1
        if name == "all":
            return any(args_required), next_index
        if name == "any":
            return bool(args_required) and all(args_required), next_index
        if name == "not":
            return False, next_index
        return False, next_index

    if cursor < len(expression) and expression[cursor] == "=":
        return False, _skip_cfg_value(expression, cursor + 1)

    return name == "test", cursor


def _skip_cfg_value(expression: str, index: int) -> int:
    cursor = _skip_whitespace(expression, index)
    in_string = False
    while cursor < len(expression):
        char = expression[cursor]
        if in_string:
            if char == "\\" and cursor + 1 < len(expression):
                cursor += 2
                continue
            if char == '"':
                in_string = False
            cursor += 1
            continue

        if char == '"':
            in_string = True
            cursor += 1
            continue
        if char in {",", ")"}:
            break
        cursor += 1
    return cursor


def _parse_identifier(text: str, index: int) -> tuple[str | None, int]:
    if index >= len(text):
        return None, index
    if not (text[index].isalpha() or text[index] == "_"):
        return None, index
    cursor = index + 1
    while cursor < len(text) and (text[cursor].isalnum() or text[cursor] == "_"):
        cursor += 1
    return text[index:cursor], cursor


def _skip_whitespace(text: str, index: int) -> int:
    cursor = index
    while cursor < len(text) and text[cursor].isspace():
        cursor += 1
    return cursor


def _find_matching_delimiter(
    text: str,
    start_index: int,
    opening: str,
    closing: str,
) -> int | None:
    depth = 0
    index = start_index
    while index < len(text):
        char = text[index]
        if text.startswith("//", index):
            index = _line_end(text, index)
            continue
        if text.startswith("/*", index):
            index = _block_comment_end(text, index)
            continue
        if char == '"':
            index = _quoted_string_end(text, index, '"')
            continue
        if char == "'" and _looks_like_char_literal_start(text, index):
            index = _quoted_string_end(text, index, "'")
            continue
        if char == "r" and _looks_like_raw_string_start(text, index):
            index = _raw_string_end(text, index)
            continue
        if char == opening:
            depth += 1
            index += 1
            continue
        if char == closing:
            depth -= 1
            if depth == 0:
                return index
        index += 1

    return None


def _line_end(text: str, index: int) -> int:
    newline = text.find("\n", index)
    return len(text) if newline == -1 else newline + 1


def _block_comment_end(text: str, index: int) -> int:
    depth = 1
    cursor = index + 2
    while cursor < len(text):
        if text.startswith("/*", cursor):
            depth += 1
            cursor += 2
            continue
        if text.startswith("*/", cursor):
            depth -= 1
            cursor += 2
            if depth == 0:
                return cursor
            continue
        cursor += 1
    return len(text)


def _raw_string_end(text: str, index: int) -> int:
    cursor = index + 1
    hash_count = 0
    while cursor < len(text) and text[cursor] == "#":
        hash_count += 1
        cursor += 1
    if cursor >= len(text) or text[cursor] != '"':
        return index + 1
    cursor += 1
    terminator = '"' + ("#" * hash_count)
    end = text.find(terminator, cursor)
    if end == -1:
        return len(text)
    return end + len(terminator)


def _quoted_string_end(text: str, index: int, quote: str) -> int:
    cursor = index + 1
    while cursor < len(text):
        char = text[cursor]
        if char == "\\":
            cursor += 2
            continue
        if char == quote:
            return cursor + 1
        cursor += 1
    return len(text)


def _looks_like_raw_string_start(text: str, index: int) -> bool:
    if index >= len(text) or text[index] != "r":
        return False
    cursor = index + 1
    while cursor < len(text) and text[cursor] == "#":
        cursor += 1
    return cursor < len(text) and text[cursor] == '"'


def _looks_like_char_literal_start(text: str, index: int) -> bool:
    if index + 2 >= len(text):
        return False

    next_char = text[index + 1]
    if next_char == "\\":
        cursor = index + 2
        if cursor < len(text) and text[cursor] in {"x", "u"}:
            cursor += 1
            while cursor < len(text) and text[cursor] != "'":
                cursor += 1
            return cursor < len(text) and text[cursor] == "'"
        return index + 3 < len(text) and text[index + 3] == "'"

    if next_char.isalpha() or next_char == "_":
        return False

    return text[index + 2] == "'"


def _strip_comments_preserve_lines(text: str) -> str:
    result: list[str] = []
    index = 0
    while index < len(text):
        if text.startswith("//", index):
            result.append("  ")
            index += 2
            while index < len(text) and text[index] != "\n":
                result.append(" ")
                index += 1
            continue
        if text.startswith("/*", index):
            result.append("  ")
            index += 2
            depth = 1
            while index < len(text) and depth > 0:
                if text.startswith("/*", index):
                    result.append("  ")
                    depth += 1
                    index += 2
                    continue
                if text.startswith("*/", index):
                    result.append("  ")
                    depth -= 1
                    index += 2
                    continue
                result.append("\n" if text[index] == "\n" else " ")
                index += 1
            continue
        if text[index] == '"':
            literal_end = _quoted_string_end(text, index, '"')
            result.extend(text[index:literal_end])
            index = literal_end
            continue
        if text[index] == "r" and _looks_like_raw_string_start(text, index):
            literal_end = _raw_string_end(text, index)
            result.extend(text[index:literal_end])
            index = literal_end
            continue
        if text[index] == "'" and _looks_like_char_literal_start(text, index):
            literal_end = _quoted_string_end(text, index, "'")
            result.extend(text[index:literal_end])
            index = literal_end
            continue
        result.append(text[index])
        index += 1
    return "".join(result)


def _line_number(content: str, offset: int) -> int:
    return content.count("\n", 0, offset) + 1


def _merge_line_ranges(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    if not ranges:
        return []

    sorted_ranges = sorted(ranges)
    merged: list[tuple[int, int]] = [sorted_ranges[0]]
    for start, end in sorted_ranges[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end + 1:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return merged
