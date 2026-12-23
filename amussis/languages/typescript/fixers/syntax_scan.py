"""Small syntax helpers reused by TypeScript fixers."""

from __future__ import annotations

from typing import NamedTuple

_CHAR_DEPTH_DELTA: dict[str, tuple[str, int]] = {
    "(": ("parens", 1),
    ")": ("parens", -1),
    "{": ("braces", 1),
    "}": ("braces", -1),
    "[": ("brackets", 1),
    "]": ("brackets", -1),
}


def _iter_code_chars(
    text: str, start: int = 0
) -> list[tuple[int, str, bool]]:
    """Yield source characters while skipping comments outside strings."""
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


class _CodeMask(NamedTuple):
    """Masked TypeScript text plus lexical facts the fixers need."""

    text: str
    open_block_comment: bool
    tagged_template: bool
    template_interpolation: bool


def _mask_code(text: str) -> _CodeMask:
    """Replace literals with ``_lit`` and comments with spaces/newlines.

    Spacing is preserved for comments so tokens separated only by a comment
    (``await/*x*/pending``) do not fuse into one identifier.  The flags report
    a block comment continuing past *text*, a tagged template and a template
    substitution so callers can keep the enclosing declaration.
    """
    out: list[str] = []
    i = 0
    length = len(text)
    last_code_char: str | None = None
    open_block_comment = False
    tagged_template = False
    template_interpolation = False

    def _blank(span: str) -> None:
        out.extend(
            "\n" if ch == "\n" else ("\r" if ch == "\r" else " ") for ch in span
        )

    def _literal(span: str) -> None:
        out.append("_lit")
        out.extend(ch for ch in span if ch in "\r\n")

    while i < length:
        ch = text[i]
        if ch == "/" and i + 1 < length and text[i + 1] == "/":
            start = i
            i += 2
            while i < length and text[i] not in "\r\n":
                i += 1
            _blank(text[start:i])
            continue
        if ch == "/" and i + 1 < length and text[i + 1] == "*":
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
        if ch in {"'", '"'}:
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
            _literal(text[start:min(i, length)])
            last_code_char = "_"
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
                if text[i] == "$" and i + 1 < length and text[i + 1] == "{":
                    template_interpolation = True
                if text[i] == "`":
                    i += 1
                    break
                i += 1
            _literal(text[start:min(i, length)])
            last_code_char = "_"
            continue
        out.append(ch)
        if ch not in " \t\r\n":
            last_code_char = ch
        i += 1

    return _CodeMask(
        text="".join(out),
        open_block_comment=open_block_comment,
        tagged_template=tagged_template,
        template_interpolation=template_interpolation,
    )


_CONTROL_KEYWORDS = frozenset({"if", "for", "while", "with", "switch", "catch"})
_REGEX_PREFIX_TOKENS = frozenset("([{},;:?=!~&|^+-*%<>") | {"=>"}
_REGEX_PREFIX_KEYWORDS = frozenset(
    {
        "return", "case", "throw", "typeof", "void", "delete", "in", "of",
        "instanceof", "new", "yield", "await", "else", "do",
    }
)
_MEMBER_PREFIX_TOKENS = frozenset({".", "?.", "#"})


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
    """End index after a regex literal, or None if it does not close."""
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


def _regex_allowed(previous: str | None) -> bool:
    return previous is None or (
        previous in _REGEX_PREFIX_TOKENS or previous in _REGEX_PREFIX_KEYWORDS
    )


def _scan_prefix_tokens(text: str) -> list[str]:
    """Tokenize code, skipping comments/literals; unclosed quotes stay plain."""
    tokens: list[str] = []
    i = 0
    length = len(text)
    previous: str | None = None
    while i < length:
        ch = text[i]
        if ch in " \t\r\n\f\v":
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
                end = _scan_regex(text, i)
                if end is not None:
                    tokens.append("_lit")
                    previous = "_lit"
                    i = end
                    continue
        if ch in "'\"":
            end = _scan_quoted(text, ch, i)
            if end is not None:
                tokens.append("_lit")
                previous = "_lit"
                i = end
                continue
            i += 1
            continue
        if ch == "`":
            end = _scan_template(text, i)
            if end is not None:
                tokens.append("_lit")
                previous = "_lit"
                i = end
                continue
            i += 1
            continue
        if _is_ident_char(ch):
            j = i + 1
            while j < length and _is_ident_char(text[j]):
                j += 1
            previous = text[i:j]
            tokens.append(previous)
            i = j
            continue
        if ch in "=?" and i + 1 < length and text[i + 1] in ">.":
            previous = text[i : i + 2]
            tokens.append(previous)
            i += 2
            continue
        if ch in "+-" and i + 1 < length and text[i + 1] == ch:
            previous = text[i : i + 2]
            tokens.append(previous)
            i += 2
            continue
        previous = ch
        tokens.append(ch)
        i += 1
    return tokens


def _is_control_header_suffix(tokens: list[str]) -> bool:
    """True when *tokens* end in a control header awaiting its body."""
    if not tokens:
        return False
    last = tokens[-1]
    if last in {"else", "do"}:
        return len(tokens) == 1 or tokens[-2] not in _MEMBER_PREFIX_TOKENS
    if last != ")":
        return False
    depth = 0
    index = len(tokens) - 1
    while index >= 0:
        depth += (tokens[index] == ")") - (tokens[index] == "(")
        if depth == 0 and tokens[index] == "(":
            break
        index -= 1
    if depth != 0 or index <= 0:
        return False
    keyword_index = index - 1
    keyword = tokens[keyword_index]
    if keyword == "await" and keyword_index > 0 and tokens[keyword_index - 1] == "for":
        keyword_index -= 1
        keyword = "for"
    if keyword not in _CONTROL_KEYWORDS:
        return False
    if keyword_index > 0 and tokens[keyword_index - 1] in _MEMBER_PREFIX_TOKENS:
        return False
    if keyword == "while" and keyword_index > 0 and tokens[keyword_index - 1] == "}":
        brace = keyword_index - 1
        depth = 0
        while brace >= 0:
            depth += (tokens[brace] == "}") - (tokens[brace] == "{")
            if depth == 0 and tokens[brace] == "{":
                break
            brace -= 1
        if brace > 0 and tokens[brace - 1] == "do":
            return False
    return True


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
    return _is_control_header_suffix(_scan_prefix_tokens("".join(lines[:index])))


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
    for offset, ch, in_s in _iter_code_chars(text):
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
    for i, ch, in_s in _iter_code_chars(text, start_pos):
        if not in_s and ch == "{":
            brace_pos = i
            break
    if brace_pos is None:
        return None

    depth = 0
    for i, ch, in_s in _iter_code_chars(text, brace_pos):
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
    "collapse_blank_lines",
    "extract_body_between_braces",
    "find_balanced_end",
    "is_braceless_control_body",
]
