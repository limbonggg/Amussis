"""Masking helpers for :mod:`amussis.languages.typescript.fixers.syntax_tokens`."""

from __future__ import annotations

from dataclasses import dataclass

from amussis.languages.typescript.fixers.syntax_tokens_core import (
    CodeMask,
    LITERAL_SENTINEL,
    _MASK_WHITESPACE,
    _SPLITLINE_CHARS,
    _TOKEN_WHITESPACE,
    _match_ordinary_token,
    _regex_allowed,
    _scan_quoted,
    _scan_regex_literal,
    _scan_template,
    _skip_line_comment,
)


@dataclass
class _MaskState:
    text: str
    out: list[str]
    i: int = 0
    last_code_char: str | None = None
    previous: str | None = None
    open_block_comment: bool = False
    tagged_template: bool = False
    template_interpolation: bool = False


def _blank_comment(out: list[str], span: str) -> None:
    out.extend(ch if ch in _SPLITLINE_CHARS else " " for ch in span)


def _mask_literal(out: list[str], span: str) -> None:
    out.append(LITERAL_SENTINEL)
    index = 0
    span_length = len(span)
    while index < span_length:
        ch = span[index]
        if ch == "\r" and index + 1 < span_length and span[index + 1] == "\n":
            out.append("\r\n")
            index += 2
        elif ch in _SPLITLINE_CHARS:
            out.append(ch)
            index += 1
        else:
            index += 1
            continue
        if index < span_length:
            out.append(LITERAL_SENTINEL)


def _mask_comment(
    text: str, i: int, out: list[str]
) -> tuple[int, bool] | None:
    if i + 1 >= len(text):
        return None
    nxt = text[i + 1]
    if nxt == "/":
        end = _skip_line_comment(text, i + 2)
        _blank_comment(out, text[i:end])
        return end, False
    if nxt == "*":
        end = text.find("*/", i + 2)
        if end == -1:
            _blank_comment(out, text[i:])
            return len(text), True
        end += 2
        _blank_comment(out, text[i:end])
        return end, False
    return None


def _mask_regex_literal(
    text: str, i: int, previous: str | None, out: list[str]
) -> int | None:
    if not _regex_allowed(previous):
        return None
    end = _scan_regex_literal(text, i)
    if end is None:
        return None
    _mask_literal(out, text[i:end])
    return end


def _mask_quoted_literal(
    text: str, i: int, ch: str, out: list[str]
) -> int | None:
    end = _scan_quoted(text, ch, i)
    if end is None:
        return None
    _mask_literal(out, text[i:end])
    return end


def _mask_template_literal(
    text: str, i: int, out: list[str]
) -> tuple[int | None, bool]:
    end, had_interpolation = _scan_template(text, i)
    if end is None:
        return None, False
    _mask_literal(out, text[i:end])
    return end, had_interpolation


def _is_tagged_template(last_code_char: str | None) -> bool:
    return last_code_char is not None and (
        last_code_char.isalnum() or last_code_char in "_$)]"
    )


def _mask_slash_token(
    text: str, i: int, previous: str | None, out: list[str]
) -> tuple[int, str] | None:
    comment = _mask_comment(text, i, out)
    if comment is not None:
        comment_end, is_open = comment
        return comment_end, "open" if is_open else "comment"
    regex_end = _mask_regex_literal(text, i, previous, out)
    if regex_end is None:
        return None
    return regex_end, "regex"


def _consume_slash(state: _MaskState) -> bool:
    slash = _mask_slash_token(state.text, state.i, state.previous, state.out)
    if slash is None:
        return False
    state.i, kind = slash
    if kind == "open":
        state.open_block_comment = True
        return True
    if kind == "regex":
        state.last_code_char = "_"
        state.previous = LITERAL_SENTINEL
    return True


def _consume_whitespace(state: _MaskState, ch: str) -> None:
    state.out.append(ch)
    if ch not in _MASK_WHITESPACE:
        state.last_code_char = ch
    state.i += 1


def _consume_quote(state: _MaskState, ch: str) -> None:
    end = _mask_quoted_literal(state.text, state.i, ch, state.out)
    if end is None:
        state.i += 1
        return
    state.last_code_char = "_"
    state.previous = LITERAL_SENTINEL
    state.i = end


def _consume_template(state: _MaskState) -> None:
    if _is_tagged_template(state.last_code_char):
        state.tagged_template = True
    end, had_interpolation = _mask_template_literal(state.text, state.i, state.out)
    if end is None:
        state.i += 1
        return
    if had_interpolation:
        state.template_interpolation = True
    state.last_code_char = "_"
    state.previous = LITERAL_SENTINEL
    state.i = end


def _consume_ordinary(state: _MaskState) -> None:
    token, end = _match_ordinary_token(state.text, state.i)
    state.out.append(token)
    state.last_code_char = token[-1]
    state.previous = token
    state.i = end


def mask_code_impl(text: str) -> CodeMask:
    state = _MaskState(text=text, out=[])
    length = len(text)
    while state.i < length:
        ch = text[state.i]
        if ch == "/" and _consume_slash(state):
            if state.open_block_comment:
                break
            continue
        if ch in _TOKEN_WHITESPACE:
            _consume_whitespace(state, ch)
            continue
        if ch in "'\"":
            _consume_quote(state, ch)
            continue
        if ch == "`":
            _consume_template(state)
            continue
        _consume_ordinary(state)
    return CodeMask(
        text="".join(state.out),
        open_block_comment=state.open_block_comment,
        tagged_template=state.tagged_template,
        template_interpolation=state.template_interpolation,
    )
