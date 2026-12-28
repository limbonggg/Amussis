"""Lexical scanning helpers shared by the TypeScript fixers.

Literals collapse to :data:`LITERAL_SENTINEL`, a NUL-prefixed token that can
never be a JavaScript identifier, while comments are skipped or blanked
without changing line structure.  Regex and division disambiguation uses the
prefix token seen before a slash, matching the prefix tokenizer so code
masking never hides a real division.
"""

from __future__ import annotations

from typing import NamedTuple

from amussis.languages.typescript.fixers.syntax_tokens_core import (
    CodeMask,
    LITERAL_SENTINEL,
    _iter_code_tokens,
    _skip_line_comment,
)

_QUOTE_CHARS = frozenset({"'", '"', "`"})


class CodeToken(NamedTuple):
    """One prefix-lexer token and the source span it covers."""

    text: str
    start: int
    end: int


def _skip_block_comment_inline(text: str, start: int) -> int:
    i = start + 2
    length = len(text)
    while i + 1 < length:
        if text[i] == "*" and text[i + 1] == "/":
            return i + 2
        i += 1
    return i


def _comment_end(text: str, i: int, ch: str) -> int | None:
    if ch != "/" or i + 1 >= len(text):
        return None
    nxt = text[i + 1]
    if nxt == "/":
        return _skip_line_comment(text, i + 2)
    if nxt == "*":
        return _skip_block_comment_inline(text, i)
    return None


def iter_code_chars(
    text: str, start: int = 0
) -> list[tuple[int, str, bool]]:
    """Yield ``(index, char, in_string)`` pairs, skipping comments."""
    result: list[tuple[int, str, bool]] = []
    in_string: str | None = None
    escape = False
    i = start
    length = len(text)

    while i < length:
        ch = text[i]
        if in_string:
            result.append((i, ch, True))
            if escape:
                escape = False
                i += 1
                continue
            if ch == "\\":
                escape = True
                i += 1
                continue
            if ch == in_string:
                in_string = None
            i += 1
            continue

        if ch in _QUOTE_CHARS:
            in_string = ch
            result.append((i, ch, True))
            i += 1
            continue
        comment_end = _comment_end(text, i, ch)
        if comment_end is not None:
            i = comment_end
            continue

        result.append((i, ch, False))
        i += 1

    return result


def mask_code(text: str) -> CodeMask:
    """Replace literals with :data:`LITERAL_SENTINEL` and comments with space.

    Spacing is preserved for comments so tokens separated only by a comment
    (``await/*x*/pending``) do not fuse into one identifier.  Newlines survive
    comment and literal masking.  The flags report a block comment continuing
    past *text*, a tagged template and a template substitution so callers can
    keep the enclosing declaration.
    """
    from amussis.languages.typescript.fixers.syntax_tokens_helpers import (
        mask_code_impl,
    )

    return mask_code_impl(text)


def tokenize_code(text: str) -> list[CodeToken]:
    """Tokenize *text* into prefixes for control-header suffix checks.

    Comments and whitespace are skipped, literals become a single
    :data:`LITERAL_SENTINEL` token, and identifiers plus ``=>``/``?.``/
    ``++``/``--`` are grouped.  Unclosed quotes/templates keep the old
    fallback of dropping the opener and lexing the rest as code.
    """
    return [
        CodeToken(token, start, end)
        for token, start, end in _iter_code_tokens(text)
    ]


__all__ = [
    "CodeMask",
    "CodeToken",
    "LITERAL_SENTINEL",
    "iter_code_chars",
    "mask_code",
    "tokenize_code",
]
