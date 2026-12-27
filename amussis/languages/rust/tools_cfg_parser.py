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
    cursor = _skip_doc_comments_and_attributes(content, start)
    if cursor is None:
        return None

    module_match = _INLINE_MOD_RE.match(content, cursor)
    if module_match is not None:
        open_brace = content.find("{", module_match.start(), module_match.end())
        if open_brace == -1:
            return None
        return module_match.start(), open_brace

    fn_match = _INLINE_FN_RE.match(content, cursor)
    if fn_match is not None:
        body_brace = _find_function_body_brace(content, fn_match.end())
        if body_brace is None:
            return None
        return fn_match.start(), body_brace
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
        skipped = _skip_comment_or_literal(content, cursor)
        if skipped is not None:
            cursor = skipped
            continue
        char = content[cursor]
        if char in "([<":
            depth += 1
        elif char in ")]>":
            depth = max(0, depth - 1)
        elif depth == 0:
            if char == "{":
                return cursor
            if char == ";":
                return None
        cursor += 1
    return None


def _find_next_cfg_attribute(content: str, start: int) -> tuple[int, int, str] | None:
    cursor = start
    while True:
        attr_start = content.find("#[", cursor)
        if attr_start == -1:
            return None

        args_start = _cfg_attribute_args_start(content, attr_start)
        if args_start is None:
            cursor = attr_start + 2
            continue

        expression_end = _find_matching_delimiter(content, args_start, "(", ")")
        if expression_end is None:
            return None

        expression = content[args_start + 1 : expression_end]
        attr_end = _skip_whitespace(content, expression_end + 1)
        if not content.startswith("]", attr_end):
            cursor = attr_start + 2
            continue

        return attr_start, attr_end + 1, expression


def _cfg_attribute_args_start(content: str, attr_start: int) -> int | None:
    name_start = _skip_whitespace(content, attr_start + 2)
    name, after_name = _parse_identifier(content, name_start)
    if name != "cfg":
        return None
    after_name = _skip_whitespace(content, after_name)
    if not content.startswith("(", after_name):
        return None
    return after_name


def _find_following_inline_module(content: str, start: int) -> tuple[int, int] | None:
    cursor = _skip_doc_comments_and_attributes(content, start)
    if cursor is None:
        return None
    module_match = _INLINE_MOD_RE.match(content, cursor)
    if module_match is None:
        return None
    open_brace = content.find("{", module_match.start(), module_match.end())
    if open_brace == -1:
        return None
    return module_match.start(), open_brace


def _skip_doc_comments_and_attributes(content: str, start: int) -> int | None:
    cursor = start
    while cursor < len(content):
        cursor = _skip_whitespace(content, cursor)
        if cursor >= len(content):
            return None
        if content.startswith(("///", "//!"), cursor):
            cursor = _line_end(content, cursor)
            continue
        if content.startswith("#[", cursor):
            attr_end = _find_attribute_end(content, cursor)
            if attr_end is None:
                return None
            cursor = attr_end
            continue
        return cursor
    return None


def _find_attribute_end(content: str, start: int) -> int | None:
    if not content.startswith("#[", start):
        return None
    depth = 1
    cursor = start + 2
    while cursor < len(content):
        skipped = _skip_comment_or_literal(content, cursor)
        if skipped is not None:
            cursor = skipped
            continue
        char = content[cursor]
        if char == "[":
            depth += 1
            cursor += 1
            continue
        if char == "]":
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
    if expression.startswith("(", cursor):
        close_paren = _find_matching_delimiter(expression, cursor, "(", ")")
        if close_paren is None:
            return False, len(expression)

        args_required = _parse_cfg_arguments(expression, cursor + 1, close_paren)
        next_index = close_paren + 1
        if name == "all":
            return any(args_required), next_index
        if name == "any":
            return bool(args_required) and all(args_required), next_index
        return False, next_index

    if expression.startswith("=", cursor):
        return False, _skip_cfg_value(expression, cursor + 1)

    return name == "test", cursor


def _parse_cfg_arguments(
    expression: str,
    start_index: int,
    close_paren: int,
) -> list[bool]:
    args_required: list[bool] = []
    arg_cursor = start_index
    while arg_cursor < close_paren:
        arg_cursor = _skip_whitespace(expression, arg_cursor)
        if arg_cursor >= close_paren:
            break
        arg_required, next_cursor = _parse_cfg_predicate(expression, arg_cursor)
        args_required.append(arg_required)
        if next_cursor <= arg_cursor:
            next_cursor = arg_cursor + 1
        arg_cursor = _skip_whitespace(expression, next_cursor)
        arg_cursor = _advance_past_cfg_comma(expression, arg_cursor, close_paren)
    return args_required


def _advance_past_cfg_comma(expression: str, index: int, close_paren: int) -> int:
    cursor = index
    while cursor < close_paren and expression[cursor] != ",":
        cursor += 1
    if cursor < close_paren:
        cursor += 1
    return cursor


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
        skipped = _skip_comment_or_literal(text, index)
        if skipped is not None:
            index = skipped
            continue
        char = text[index]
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
        return _escaped_char_literal_is_closed(text, index)
    if next_char.isalpha() or next_char == "_":
        return False
    return text[index + 2] == "'"


def _escaped_char_literal_is_closed(text: str, index: int) -> bool:
    cursor = index + 2
    if cursor < len(text) and text[cursor] in {"x", "u"}:
        return text.find("'", cursor + 1) != -1
    return index + 3 < len(text) and text[index + 3] == "'"


def _strip_comments_preserve_lines(text: str) -> str:
    result: list[str] = []
    index = 0
    while index < len(text):
        comment_end = _comment_end(text, index)
        if comment_end is not None:
            result.append(_mask_comment(text[index:comment_end]))
            index = comment_end
            continue
        literal_end = _literal_end(text, index)
        if literal_end is not None:
            result.extend(text[index:literal_end])
            index = literal_end
            continue
        result.append(text[index])
        index += 1
    return "".join(result)


def _comment_end(text: str, index: int) -> int | None:
    if text.startswith("//", index):
        return _line_end(text, index)
    if text.startswith("/*", index):
        return _block_comment_end(text, index)
    return None


def _mask_comment(comment: str) -> str:
    return "".join("\n" if char == "\n" else " " for char in comment)


def _literal_end(text: str, index: int) -> int | None:
    if text[index] == '"':
        return _quoted_string_end(text, index, '"')
    if text[index] == "r" and _looks_like_raw_string_start(text, index):
        return _raw_string_end(text, index)
    if text[index] == "'" and _looks_like_char_literal_start(text, index):
        return _quoted_string_end(text, index, "'")
    return None


def _skip_comment_or_literal(text: str, index: int) -> int | None:
    if text.startswith("//", index):
        return _line_end(text, index)
    if text.startswith("/*", index):
        return _block_comment_end(text, index)
    return _literal_end(text, index)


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
