"""Small syntax helpers reused by TypeScript fixers."""

from __future__ import annotations

import re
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


_CONTROL_HEADER_RE = re.compile(
    r"^(?:(?:\}\s*)?else\s+if|if|for(?:\s+await)?|while|switch|with|catch)\s*\("
)
_BARE_CONTROL_HEADER_RE = re.compile(r"^(?:\}\s*)?else$|^do$")
_BARE_TRAILING_COMMENT_RE = re.compile(r"(?://.*|/\*.*\*/\s*)$")
_TRAILING_CLOSE_PAREN_RE = re.compile(r"\)\s*(?://.*|/\*.*\*/\s*)?$")


def _line_ends_with_paren(line: str) -> bool:
    stripped = line.strip()
    if stripped.endswith(")"):
        return True
    return _TRAILING_CLOSE_PAREN_RE.search(stripped) is not None


def _previous_code_lines(
    lines: list[str], index: int, *, limit: int = 80
) -> list[str]:
    """Return stripped code lines before *index*, newest first.

    Blank and comment-only lines (including multi-line block comments) are
    skipped with line-local rules instead of masking the whole file prefix:
    a regex or JSX quote earlier in the file must not swallow later lines.
    """
    result: list[str] = []
    in_block_comment = False
    for idx in range(index - 1, -1, -1):
        if len(result) >= limit:
            break
        stripped = lines[idx].strip()
        if in_block_comment:
            start = stripped.find("/*")
            if start != -1:
                in_block_comment = False
                before = stripped[:start].strip()
                if before:
                    result.append(before)
            continue
        if not stripped or stripped.startswith("//"):
            continue
        if stripped.startswith("/*"):
            end = stripped.find("*/", 2)
            if end == -1:
                in_block_comment = True
                continue
            stripped = stripped[end + 2 :].strip()
            if not stripped or stripped.startswith("//"):
                continue
        elif stripped.endswith("*/") and "/*" not in stripped:
            in_block_comment = True
            continue
        result.append(stripped)
    return result


def is_braceless_control_body(lines: list[str], index: int) -> bool:
    """True when the statement at *index* is a braceless control body.

    Blank and comment-only lines between a control header and its single
    statement are ignored, matching the parser.  The header must be an
    actual control structure: ``if (...)``, ``else if (...)``, ``while
    (...)``, ``for (...)``, ``for await (...)``, ``switch (...)``,
    ``with (...)`` or ``catch (...)`` ending the line or closing a
    multi-line header, or the parenthesis-free ``else``/``do`` forms
    (including ``} else``).  A multiline call closing in ``)`` is not a
    header.  A statement on the next line is that header's whole body, so
    removing or rewriting it would change which statement the header
    guards.
    """
    if index <= 0:
        return False
    previous = _previous_code_lines(lines, index)
    if not previous:
        return False
    prev = previous[0]
    bare = _BARE_TRAILING_COMMENT_RE.sub("", prev).strip()
    if _BARE_CONTROL_HEADER_RE.fullmatch(bare):
        return True
    if _CONTROL_HEADER_RE.match(prev) and _line_ends_with_paren(prev):
        # Covers single-line headers, including conditions that contain
        # regex literals with parentheses or quotes.
        return True
    if not _line_ends_with_paren(prev):
        return False
    for candidate in previous[1:]:
        match = _CONTROL_HEADER_RE.match(candidate)
        if match is None or _line_ends_with_paren(candidate):
            continue
        if candidate.endswith((";", "{", "}")):
            continue
        return True
    return False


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
