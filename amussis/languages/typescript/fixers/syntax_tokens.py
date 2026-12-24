"""Lexical scanning helpers shared by the TypeScript fixers.

Literals collapse to :data:`LITERAL_SENTINEL`, a NUL-prefixed token that can
never be a JavaScript identifier, while comments are skipped or blanked
without changing line structure.  Regex and division disambiguation uses the
prefix token seen before a slash, matching the prefix tokenizer so code
masking never hides a real division.
"""

from __future__ import annotations

from typing import NamedTuple

LITERAL_SENTINEL = "\x00lit"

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
_TOKEN_WHITESPACE = " \t\r\n\f\v"
_MASK_WHITESPACE = " \t\r\n"


class CodeMask(NamedTuple):
    """Masked TypeScript text plus lexical facts the fixers need."""

    text: str
    open_block_comment: bool
    tagged_template: bool
    template_interpolation: bool


class CodeToken(NamedTuple):
    """One prefix-lexer token and the source span it covers."""

    text: str
    start: int
    end: int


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

        if ch in {"'", '"', "`"}:
            in_string = ch
            result.append((i, ch, True))
            i += 1
            continue
        if ch == "/" and i + 1 < length and text[i + 1] == "/":
            i += 2
            while i < length and text[i] != "\n":
                i += 1
            continue
        if ch == "/" and i + 1 < length and text[i + 1] == "*":
            i += 2
            while i + 1 < length:
                if text[i] == "*" and text[i + 1] == "/":
                    i += 2
                    break
                i += 1
            continue

        result.append((i, ch, False))
        i += 1

    return result


def _is_ident_char(ch: str) -> bool:
    return ch.isalnum() or ch in "_$"


def _skip_line_comment(text: str, start: int) -> int:
    newline = text.find("\n", start)
    return len(text) if newline == -1 else newline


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


def _scan_template(text: str, start: int) -> int | None:
    """End index after a template literal's closing backtick."""
    i = start + 1
    length = len(text)
    brace_depth = 0
    while i < length:
        ch = text[i]
        if brace_depth == 0:
            if ch == "\\":
                i += 2
                continue
            if ch == "`":
                return i + 1
            if ch == "$" and i + 1 < length and text[i + 1] == "{":
                brace_depth = 1
                i += 2
                continue
            i += 1
            continue
        if ch in "'\"":
            end = _scan_quoted(text, ch, i)
            i = end if end is not None else i + 1
            continue
        if ch == "`":
            end = _scan_template(text, i)
            i = end if end is not None else i + 1
            continue
        if ch == "/" and i + 1 < length and text[i + 1] in "/*":
            if text[i + 1] == "/":
                i = _skip_line_comment(text, i + 2)
            else:
                i = _skip_block_comment(text, i + 2)
            continue
        if ch == "{":
            brace_depth += 1
        elif ch == "}":
            brace_depth -= 1
        i += 1
    return None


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
        if ch in "\r\n":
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


def _regex_allowed(previous: str | None) -> bool:
    return previous is None or (
        previous in _REGEX_PREFIX_TOKENS or previous in _REGEX_PREFIX_KEYWORDS
    )


def _match_ordinary_token(text: str, i: int) -> tuple[str, int]:
    """Match an identifier or grouped operator, else one character."""
    ch = text[i]
    length = len(text)
    if _is_ident_char(ch):
        j = i + 1
        while j < length and _is_ident_char(text[j]):
            j += 1
        return text[i:j], j
    if ch in "=?" and i + 1 < length and text[i + 1] in ">.":
        return text[i : i + 2], i + 2
    if ch in "+-" and i + 1 < length and text[i + 1] == ch:
        return text[i : i + 2], i + 2
    return ch, i + 1


def mask_code(text: str) -> CodeMask:
    """Replace literals with :data:`LITERAL_SENTINEL` and comments with space.

    Spacing is preserved for comments so tokens separated only by a comment
    (``await/*x*/pending``) do not fuse into one identifier.  Newlines survive
    comment and literal masking.  The flags report a block comment continuing
    past *text*, a tagged template and a template substitution so callers can
    keep the enclosing declaration.
    """
    out: list[str] = []
    i = 0
    length = len(text)
    last_code_char: str | None = None
    previous: str | None = None
    open_block_comment = False
    tagged_template = False
    template_interpolation = False

    def _blank(span: str) -> None:
        out.extend(
            "\n" if ch == "\n" else ("\r" if ch == "\r" else " ") for ch in span
        )

    def _literal(span: str) -> None:
        out.append(LITERAL_SENTINEL)
        out.extend(ch for ch in span if ch in "\r\n")

    while i < length:
        ch = text[i]
        if ch == "/" and i + 1 < length:
            nxt = text[i + 1]
            if nxt == "/":
                start = i
                i += 2
                while i < length and text[i] not in "\r\n":
                    i += 1
                _blank(text[start:i])
                continue
            if nxt == "*":
                start = i
                end = text.find("*/", i + 2)
                if end == -1:
                    open_block_comment = True
                    _blank(text[start:])
                    i = length
                    break
                i = end + 2
                _blank(text[start:i])
                continue
            if _regex_allowed(previous):
                end = _scan_regex_literal(text, i)
                if end is not None:
                    _literal(text[i:end])
                    last_code_char = "_"
                    previous = LITERAL_SENTINEL
                    i = end
                    continue
        if ch in _TOKEN_WHITESPACE:
            out.append(ch)
            if ch not in _MASK_WHITESPACE:
                last_code_char = ch
            i += 1
            continue
        if ch in "'\"":
            start = i
            i += 1
            while i < length:
                if text[i] == "\\":
                    i += 2
                    continue
                if text[i] == ch:
                    i += 1
                    break
                i += 1
            _literal(text[start : min(i, length)])
            last_code_char = "_"
            previous = LITERAL_SENTINEL
            continue
        if ch == "`":
            if last_code_char is not None and (
                last_code_char.isalnum() or last_code_char in "_$)]"
            ):
                tagged_template = True
            start = i
            i += 1
            while i < length:
                if text[i] == "\\":
                    i += 2
                    continue
                if (
                    text[i] == "$"
                    and i + 1 < length
                    and text[i + 1] == "{"
                ):
                    template_interpolation = True
                if text[i] == "`":
                    i += 1
                    break
                i += 1
            _literal(text[start : min(i, length)])
            last_code_char = "_"
            previous = LITERAL_SENTINEL
            continue
        token, end = _match_ordinary_token(text, i)
        out.append(token)
        last_code_char = token[-1]
        previous = token
        i = end

    return CodeMask(
        text="".join(out),
        open_block_comment=open_block_comment,
        tagged_template=tagged_template,
        template_interpolation=template_interpolation,
    )


def tokenize_code(text: str) -> list[CodeToken]:
    """Tokenize *text* into prefixes for control-header suffix checks.

    Comments and whitespace are skipped, literals become a single
    :data:`LITERAL_SENTINEL` token, and identifiers plus ``=>``/``?.``/
    ``++``/``--`` are grouped.  Unclosed quotes/templates keep the old
    fallback of dropping the opener and lexing the rest as code.
    """
    tokens: list[CodeToken] = []
    i = 0
    length = len(text)
    previous: str | None = None
    while i < length:
        ch = text[i]
        if ch in _TOKEN_WHITESPACE:
            i += 1
            continue
        if ch == "/" and i + 1 < length:
            nxt = text[i + 1]
            if nxt == "/":
                i = _skip_line_comment(text, i + 2)
                continue
            if nxt == "*":
                i = _skip_block_comment(text, i + 2)
                continue
            if _regex_allowed(previous):
                end = _scan_regex_literal(text, i)
                if end is not None:
                    tokens.append(CodeToken(LITERAL_SENTINEL, i, end))
                    previous = LITERAL_SENTINEL
                    i = end
                    continue
        if ch in "'\"":
            end = _scan_quoted(text, ch, i)
            if end is not None:
                tokens.append(CodeToken(LITERAL_SENTINEL, i, end))
                previous = LITERAL_SENTINEL
                i = end
                continue
            i += 1
            continue
        if ch == "`":
            end = _scan_template(text, i)
            if end is not None:
                tokens.append(CodeToken(LITERAL_SENTINEL, i, end))
                previous = LITERAL_SENTINEL
                i = end
                continue
            i += 1
            continue
        token, end = _match_ordinary_token(text, i)
        tokens.append(CodeToken(token, i, end))
        previous = token
        i = end
    return tokens


__all__ = [
    "CodeMask",
    "CodeToken",
    "LITERAL_SENTINEL",
    "iter_code_chars",
    "mask_code",
    "tokenize_code",
]
