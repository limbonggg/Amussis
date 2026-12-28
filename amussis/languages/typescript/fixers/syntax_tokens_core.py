"""Shared lexical primitives for the TypeScript token scanner and masker.

Split out of :mod:`amussis.languages.typescript.fixers.syntax_tokens` so the
masking helpers import from a neutral owner instead of back from the scanner
facade, keeping the dependency one-way.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import NamedTuple

LITERAL_SENTINEL = "\x00lit"
_JS_LINE_TERMINATORS = "\r\n\u2028\u2029"
_SPLITLINE_CHARS = "\r\n\v\f\x1c\x1d\x1e\x85\u2028\u2029"

_REGEX_PREFIX_TOKENS = frozenset("([{},;:?=!~&|^+-*%<>") | {"=>"}
_REGEX_PREFIX_KEYWORDS = frozenset(
    {
        "return",
        "case",
        "throw",
        "typeof",
        "void",
        "delete",
        "in",
        "of",
        "instanceof",
        "new",
        "yield",
        "await",
        "else",
        "do",
    }
)
_REGEX_FLAGS = frozenset("dgimsuvy")
_TOKEN_WHITESPACE = " \t\r\n\f\v\u2028\u2029"
_MASK_WHITESPACE = " \t\r\n"


class CodeMask(NamedTuple):
    """Masked TypeScript text plus lexical facts the fixers need."""

    text: str
    open_block_comment: bool
    tagged_template: bool
    template_interpolation: bool


def _is_ident_char(ch: str) -> bool:
    return ch.isalnum() or ch in "_$"


def _skip_line_comment(text: str, start: int) -> int:
    i = start
    length = len(text)
    while i < length and text[i] not in _JS_LINE_TERMINATORS:
        i += 1
    return i


def _skip_block_comment(text: str, start: int) -> int:
    end = text.find("*/", start)
    return len(text) if end == -1 else end + 2


def _scan_quoted(text: str, quote: str, start: int) -> int | None:
    """End index of a single/double quoted string, or None if unclosed."""
    i = start + 1
    length = len(text)
    while i < length:
        ch = text[i]
        if ch == "\\":
            i += 1
            if i < length and text[i] == "\r":
                i += 1
                if i < length and text[i] == "\n":
                    i += 1
            elif i < length:
                i += 1
            continue
        if ch == quote:
            return i + 1
        if ch in "\r\n":
            return None
        i += 1
    return None


def _iter_code_tokens(
    text: str, start: int = 0
) -> Iterator[tuple[str, int, int]]:
    """Yield ``(token, start, end)`` for non-comment code spans from *start*."""
    i = start
    length = len(text)
    previous: str | None = None
    while i < length:
        ch = text[i]
        if ch in _TOKEN_WHITESPACE:
            i += 1
            continue
        skipped = _skip_comment_or_literal(text, i, ch, previous)
        if skipped is not None:
            end, literal = skipped
            if literal:
                previous = LITERAL_SENTINEL
                yield LITERAL_SENTINEL, i, end
            i = end
            continue
        token, end = _match_ordinary_token(text, i)
        previous = token
        yield token, i, end
        i = end


def _scan_template_expression(text: str, start: int) -> int | None:
    """End index after the ``}`` closing a template substitution."""
    depth = 1
    for token, _token_start, end in _iter_code_tokens(text, start):
        if token == "{":
            depth += 1
            continue
        if token != "}":
            continue
        depth -= 1
        if depth == 0:
            return end
    return None


def _scan_template(text: str, start: int) -> tuple[int | None, bool]:
    """End index after a template literal's closing backtick.

    The second result is true when the template contains a substitution.
    """
    i = start + 1
    length = len(text)
    interpolation = False
    while i < length:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "`":
            return i + 1, interpolation
        if ch == "$" and i + 1 < length and text[i + 1] == "{":
            interpolation = True
            end = _scan_template_expression(text, i + 2)
            if end is None:
                return None, interpolation
            i = end
            continue
        i += 1
    return None, interpolation


def _scan_regex(text: str, start: int) -> int | None:
    """End index after a regex literal's closing slash, or None."""
    i = start + 1
    length = len(text)
    in_class = False
    while i < length:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch in _JS_LINE_TERMINATORS:
            return None
        if in_class:
            in_class = ch != "]"
        elif ch == "[":
            in_class = True
        elif ch == "/":
            return i + 1
        i += 1
    return None


def _scan_regex_literal(text: str, start: int) -> int | None:
    """End index after a regex literal plus its trailing flags."""
    end = _scan_regex(text, start)
    if end is None:
        return None
    while end < len(text) and text[end] in _REGEX_FLAGS:
        end += 1
    return end


def _skip_slash_token(
    text: str, i: int, previous: str | None
) -> tuple[int, bool] | None:
    """Advance past a comment or regex literal whose opening slash is at *i*."""
    if i + 1 >= len(text):
        return None
    nxt = text[i + 1]
    if nxt == "/":
        return _skip_line_comment(text, i + 2), False
    if nxt == "*":
        return _skip_block_comment(text, i + 2), False
    if not _regex_allowed(previous):
        return None
    end = _scan_regex_literal(text, i)
    if end is None:
        return None
    return end, True


def _skip_comment_or_literal(
    text: str, i: int, ch: str, previous: str | None
) -> tuple[int, bool] | None:
    """Advance past a comment or literal at *i*, reporting whether it was a literal.

    Returns ``None`` when *i* does not start a comment or literal (including a
    slash that is neither a comment nor a regex), so the caller lexes it as
    ordinary code.
    """
    if ch == "/":
        return _skip_slash_token(text, i, previous)
    if ch in "'\"":
        end = _scan_quoted(text, ch, i)
        return (end if end is not None else i + 1), end is not None
    if ch == "`":
        end, _ = _scan_template(text, i)
        return (end if end is not None else i + 1), end is not None
    return None


def _regex_allowed(previous: str | None) -> bool:
    return previous is None or (
        previous in _REGEX_PREFIX_TOKENS or previous in _REGEX_PREFIX_KEYWORDS
    )


def _scan_identifier_end(text: str, start: int) -> int:
    j = start + 1
    length = len(text)
    while j < length and _is_ident_char(text[j]):
        j += 1
    return j


def _two_char_operator(text: str, i: int, ch: str) -> str | None:
    if i + 1 >= len(text):
        return None
    nxt = text[i + 1]
    if ch in "=?" and nxt in ">.":
        return text[i : i + 2]
    if ch in "+-" and nxt == ch:
        return text[i : i + 2]
    return None


def _match_ordinary_token(text: str, i: int) -> tuple[str, int]:
    """Match an identifier or grouped operator, else one character."""
    ch = text[i]
    if _is_ident_char(ch):
        end = _scan_identifier_end(text, i)
        return text[i:end], end
    grouped = _two_char_operator(text, i, ch)
    if grouped is not None:
        return grouped, i + 2
    return ch, i + 1
