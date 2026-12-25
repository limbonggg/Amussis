"""Control-header and balanced-bracket helpers for TypeScript fixers."""

from __future__ import annotations

from typing import Sequence

from amussis.languages.typescript.fixers.syntax_tokens import (
    LITERAL_SENTINEL,
    CodeMask,
    CodeToken,
    iter_code_chars,
    mask_code,
    tokenize_code,
)

_CHAR_DEPTH_DELTA: dict[str, tuple[str, int]] = {
    "(": ("parens", 1),
    ")": ("parens", -1),
    "{": ("braces", 1),
    "}": ("braces", -1),
    "[": ("brackets", 1),
    "]": ("brackets", -1),
}
_CONTROL_KEYWORDS = frozenset({"if", "for", "while", "with", "switch", "catch"})
_MEMBER_PREFIX_TOKENS = frozenset({".", "?.", "#"})
_DO_PREFIX_TOKENS = frozenset({";", "{", "}", ")", ":", "else"})


def _token_texts(tokens: list[CodeToken]) -> list[str]:
    return [token.text for token in tokens]


def _is_do_keyword(tokens: Sequence[str], index: int) -> bool:
    """True when ``tokens[index]`` is a ``do`` keyword, not member/JSX text."""
    if tokens[index] != "do":
        return False
    return index == 0 or tokens[index - 1] in _DO_PREFIX_TOKENS


def _paren_group_keyword(tokens: Sequence[str], close_index: int) -> str | None:
    """Return the token immediately before the matching ``(``, if any."""
    if close_index < 0 or tokens[close_index] != ")":
        return None
    depth = 0
    index = close_index
    while index >= 0:
        token = tokens[index]
        if token == ")":
            depth += 1
        elif token == "(":
            depth -= 1
            if depth == 0:
                return tokens[index - 1] if index > 0 else None
        index -= 1
    return None


def _is_braceless_do_tail(tokens: Sequence[str], while_index: int) -> bool:
    """True when the ``while`` at *while_index* tail-closes a ``do`` body."""
    if while_index <= 0:
        return False
    index = while_index - 1
    if tokens[index] == "}":
        depth = 0
        while index >= 0:
            token = tokens[index]
            if token == "}":
                depth += 1
            elif token == "{":
                depth -= 1
                if depth == 0:
                    break
            index -= 1
        return index > 0 and _is_do_keyword(tokens, index - 1)
    if tokens[index] == ";":
        index -= 1
        if index < 0:
            return False
    if tokens[index] == ")" and _paren_group_keyword(tokens, index) == "while":
        # A terminated while condition belongs to an earlier statement.
        return False
    depth = 0
    while index >= 0:
        token = tokens[index]
        if token in {")", "]", "}"}:
            depth += 1
        elif token in {"(", "[", "{"}:
            if depth == 0:
                return False
            depth -= 1
        elif depth == 0:
            if token == ";":
                return False
            if token == "while" and (
                index == 0 or tokens[index - 1] not in _MEMBER_PREFIX_TOKENS
            ):
                return False
            if token == "do" and _is_do_keyword(tokens, index):
                return True
        index -= 1
    return False


def _is_control_header_suffix(
    tokens: Sequence[str], end: int | None = None
) -> bool:
    """True when *tokens* (or its first *end* entries) end in a control header."""
    count = len(tokens) if end is None else max(0, min(end, len(tokens)))
    if count == 0:
        return False
    last = tokens[count - 1]
    if last in {"else", "do"}:
        return count == 1 or tokens[count - 2] not in _MEMBER_PREFIX_TOKENS
    if last != ")":
        return False
    depth = 0
    index = count - 1
    while index >= 0:
        depth += (tokens[index] == ")") - (tokens[index] == "(")
        if depth == 0 and tokens[index] == "(":
            break
        index -= 1
    if depth != 0 or index <= 0:
        return False
    keyword_index = index - 1
    keyword = tokens[keyword_index]
    if (
        keyword == "await"
        and keyword_index > 0
        and tokens[keyword_index - 1] == "for"
    ):
        keyword_index -= 1
        keyword = "for"
    if keyword not in _CONTROL_KEYWORDS:
        return False
    if keyword_index > 0 and tokens[keyword_index - 1] in _MEMBER_PREFIX_TOKENS:
        return False
    if keyword == "while" and _is_braceless_do_tail(tokens, keyword_index):
        return False
    return True


class BracelessControlIndex:
    """Cached braceless-control queries for a fixed line list.

    The constructor tokenizes the joined text once and records per-line-boundary
    token counts.  A token spanning a queried boundary, or a comment opener
    split across one, falls back to exact prefix tokenization for that query.
    ``lines`` must not be mutated while the index is in use; build the index
    before applying edits.
    """

    def __init__(self, lines: list[str]) -> None:
        self._lines = lines
        text = "".join(lines)
        raw_tokens = tokenize_code(text)
        self._tokens = _token_texts(raw_tokens)
        offsets = [0]
        total = 0
        for line in lines:
            total += len(line)
            offsets.append(total)
        counts = [0] * len(offsets)
        spans = [False] * len(offsets)
        token_index = 0
        token_count = len(raw_tokens)
        for boundary_index, boundary in enumerate(offsets):
            while (
                token_index < token_count
                and raw_tokens[token_index].end <= boundary
            ):
                token_index += 1
            counts[boundary_index] = token_index
            if token_index < token_count:
                token = raw_tokens[token_index]
                if token.start < boundary < token.end:
                    spans[boundary_index] = True
            if (
                0 < boundary < len(text)
                and text[boundary - 1] == "/"
                and text[boundary] in "/*"
                and not (
                    token_index > 0
                    and raw_tokens[token_index - 1].end == boundary
                )
            ):
                spans[boundary_index] = True
        self._counts = counts
        self._spans = spans

    def is_braceless(self, index: int) -> bool:
        """True when the statement at line *index* is a braceless body."""
        if index <= 0:
            return False
        if index >= len(self._lines):
            return _is_control_header_suffix(self._tokens)
        if self._spans[index]:
            prefix_tokens = tokenize_code("".join(self._lines[:index]))
            return _is_control_header_suffix(_token_texts(prefix_tokens))
        return _is_control_header_suffix(self._tokens, self._counts[index])


def is_braceless_control_body(lines: list[str], index: int) -> bool:
    """True when the statement at *index* is a braceless control body.

    Scans forward through comments, strings, templates and regex literals for
    a trailing control header.  Headers may span lines, carry comments or
    newlines between keyword and ``(``, sit after earlier code or a label, and
    contain ``;``/``{``/``}`` inside the condition.  A header whose body was
    already consumed (``;``, ``{``/``}``, or another token after ``)``) does
    not count.
    """
    if index <= 0:
        return False
    prefix_tokens = tokenize_code("".join(lines[:index]))
    return _is_control_header_suffix(_token_texts(prefix_tokens))


def _line_indices(lines: list[str], start: int, stop: int) -> list[int]:
    indices: list[int] = []
    for idx in range(start, stop):
        indices.extend([idx] * len(lines[idx]))
    return indices


def find_balanced_end(
    lines: list[str], start: int, *, track: str = "parens", max_lines: int = 80
) -> int | None:
    """Find the line where brackets opened at *start* balance to zero."""
    depths = {"parens": 0, "braces": 0, "brackets": 0}
    stop = min(start + max_lines, len(lines))
    text = "".join(lines[start:stop])
    line_indices = _line_indices(lines, start, stop)
    for offset, ch, in_s in iter_code_chars(text):
        if in_s:
            continue
        delta_spec = _CHAR_DEPTH_DELTA.get(ch)
        if delta_spec is None:
            continue
        key, delta = delta_spec
        depths[key] += delta
        if delta > 0:
            continue
        idx = line_indices[offset]
        if track == "parens" and key == "parens" and depths["parens"] <= 0:
            return idx
        if track == "braces" and key == "braces" and depths["braces"] <= 0:
            return idx
        if track == "all" and key == "parens" and depths["parens"] <= 0:
            return idx
    return None


def extract_body_between_braces(text: str, search_after: str = "") -> str | None:
    """Extract content between the first ``{`` and its matching ``}``."""
    start_pos = 0
    if search_after:
        pos = text.find(search_after)
        if pos == -1:
            return None
        start_pos = pos + len(search_after)

    brace_pos = None
    for i, ch, in_s in iter_code_chars(text, start_pos):
        if not in_s and ch == "{":
            brace_pos = i
            break
    if brace_pos is None:
        return None

    depth = 0
    for i, ch, in_s in iter_code_chars(text, brace_pos):
        if in_s:
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[brace_pos + 1 : i]
    return None


def collapse_blank_lines(
    lines: list[str], removed_indices: set[int] | None = None
) -> list[str]:
    """Filter removed lines and collapse repeated blank lines."""
    result = []
    prev_blank = False
    for idx, line in enumerate(lines):
        if removed_indices and idx in removed_indices:
            continue
        is_blank = line.strip() == ""
        if is_blank and prev_blank:
            continue
        result.append(line)
        prev_blank = is_blank
    return result


__all__ = [
    "BracelessControlIndex",
    "CodeMask",
    "CodeToken",
    "LITERAL_SENTINEL",
    "collapse_blank_lines",
    "extract_body_between_braces",
    "find_balanced_end",
    "is_braceless_control_body",
    "iter_code_chars",
    "mask_code",
    "tokenize_code",
]
