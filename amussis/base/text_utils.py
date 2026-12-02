"""Text-oriented utility helpers split from the main utils facade."""

from __future__ import annotations

import math
from functools import lru_cache
from pathlib import Path
from typing import TypeGuard


def read_code_snippet(
    filepath: str,
    line: int,
    context: int = 1,
    *,
    project_root: Path | str | None = None,
) -> str | None:
    """Read ±context lines around a line number. Returns formatted string or None."""
    try:
        from amussis.base.discovery.paths import get_project_root

        root = (
            Path(project_root).resolve()
            if project_root is not None
            else get_project_root()
        )
        full = Path(filepath)
        if not full.is_absolute():
            full = root / full
        content = full.read_text(errors="replace")
    except OSError:
        return None
    lines = content.splitlines()
    if line < 1 or line > len(lines):
        return None
    start = max(0, line - 1 - context)
    end = min(len(lines), line + context)
    parts = []
    for i in range(start, end):
        ln = i + 1
        marker = "→" if ln == line else " "
        text = lines[i]
        if len(text) > 120:
            text = text[:117] + "..."
        parts.append(f"    {marker} {ln:>4} │ {text}")
    return "\n".join(parts)


def _raw_string_end(text: str, quote_index: int) -> int | None:
    """Return end-exclusive index of a C++ raw string starting at ``quote_index``.

    Matches ``R"delim(...)delim"`` where ``R`` sits immediately before the
    quote. The delimiter may be up to 16 characters and must not contain
    spaces, parentheses, or backslashes. Returns ``None`` when the shape does
    not hold so the caller can fall through to ordinary string handling.
    """
    if quote_index == 0 or text[quote_index - 1] != "R":
        return None
    cursor = quote_index + 1
    delim_start = cursor
    while cursor < len(text) and text[cursor] not in "()":
        if text[cursor] in " \\\t\n" or cursor - delim_start >= 16:
            return None
        cursor += 1
    if cursor >= len(text) or text[cursor] != "(":
        return None
    delimiter = text[delim_start:cursor]
    terminator = f"){delimiter}\""
    end = text.find(terminator, cursor + 1)
    if end == -1:
        return None
    return end + len(terminator)

def _verbatim_string_end(text: str, quote_index: int) -> int | None:
    """Return end-exclusive index of a C# verbatim/interpolated string.

    Matches ``@"...`` and ``$"..."``/``@$"..."`` (interpolated-verbatim)
    literals. Doubled quotes (``""``) are escaped quotes, newlines are legal,
    and backslashes carry no special meaning. Returns ``None`` when the shape
    does not hold so the caller can fall through to ordinary string handling.
    """
    prefix_start = quote_index - 1
    if prefix_start < 0:
        return None
    if text[prefix_start] == "@":
        pass
    elif text[prefix_start] == "$" and prefix_start >= 1 and text[prefix_start - 1] == "@":
        prefix_start -= 1
    else:
        return None
    cursor = quote_index + 1
    while cursor < len(text):
        if text[cursor] == '"':
            if cursor + 1 < len(text) and text[cursor + 1] == '"':
                cursor += 2
                continue
            return cursor + 1
        cursor += 1
    return None

def _skip_comment(text: str, index: int) -> int | None:
    if text[index] != "/" or index + 1 >= len(text):
        return None
    next_char = text[index + 1]
    if next_char == "/":
        newline_at = text.find("\n", index)
        return -1 if newline_at == -1 else newline_at
    if next_char == "*":
        end = text.find("*/", index + 2)
        return -1 if end == -1 else end + 2
    return None


@lru_cache(maxsize=4096)
def strip_c_style_comments(text: str) -> str:
    """Strip // and /* */ comments while preserving string literals.

    The result has exactly the same length and newline positions as the input:
    comment spans are blanked with spaces (newlines inside block comments are
    kept) so line numbers in the stripped text still point at the original
    lines. String literals are left untouched; C++ raw strings (``R"delim(
    ...)delim"``) and C# verbatim/interpolated strings (``@"..."``,
    ``$"..."``, ``@$"..."``) are recognized so their contents cannot open or
    close comments. An unterminated ``/*`` blanks everything to end of text
    (newlines preserved) instead of truncating it.
    """
    chars = list(text)
    i = 0
    length = len(text)
    in_str = None
    while i < length:
        ch = text[i]
        if in_str:
            if ch == "\\" and i + 1 < length:
                i += 2
                continue
            if ch == in_str:
                in_str = None
            i += 1
            continue

        if ch in ('"', "'", "`"):
            if ch == '"':
                raw_end = _raw_string_end(text, i)
                if raw_end is not None:
                    i = raw_end
                    continue
                verbatim_end = _verbatim_string_end(text, i)
                if verbatim_end is not None:
                    i = verbatim_end
                    continue
            in_str = ch
            i += 1
            continue

        skipped_to = _skip_comment(text, i)
        if skipped_to is not None:
            if skipped_to == -1:
                _mask_range(chars, i, length)
                break
            _mask_range(chars, i, skipped_to)
            i = skipped_to
            continue

        i += 1
    return "".join(chars)


def _mask_range(text: list[str], start: int, end: int) -> None:
    """Blank a half-open range while preserving its line structure."""
    for index in range(start, end):
        if text[index] != "\n":
            text[index] = " "

def _restore_interpolations(
    source: str,
    masked: list[str],
    start: int,
    end: int,
    opener: str,
) -> None:
    """Keep executable ``${...}`` / ``{...}`` expressions visible in masked text."""
    index = start
    while index < end - len(opener) + 1:
        if not source.startswith(opener, index):
            index += 1
            continue
        depth = 1
        cursor = index + len(opener)
        while cursor < end and depth:
            if source[cursor] == "{" and not source.startswith("{{", cursor):
                depth += 1
            elif source[cursor] == "}" and not source.startswith("}}", cursor):
                depth -= 1
            cursor += 1
        if depth == 0:
            for position in range(index, cursor):
                masked[position] = source[position]
            index = cursor
        else:
            index += len(opener)

def mask_string_literals(text: str) -> str:
    """Blank string-literal contents, preserving offsets and newlines.

    Regex detectors that look for dangerous *calls* must not match calls
    mentioned in prose inside a string (e.g. a remediation message saying
    "use rand()"). Interpolated expressions are executable code, not prose:
    ``${...}`` in template literals and ``{...}`` in f-strings are restored so
    detectors still see calls inside them. Delimiters and escapes are handled
    for single, double, backtick, and triple-quoted strings. C++ raw strings
    (``R"delim(...)delim"``) are masked wholesale with no interpolation
    restore — their contents are literal, never executed. C# verbatim and
    interpolated-verbatim strings (``@"..."``, ``$"..."``, ``@$"..."``) are
    likewise masked. Comments are left alone: the generic security detector
    already skips comment-only lines, and masking ``//``/``#`` here would
    misparse floor division and private fields.
    """
    masked = list(text)
    length = len(text)
    index = 0
    while index < length:
        quote = text[index]
        if quote not in ("'", '"', "`"):
            index += 1
            continue

        if quote == '"':
            raw_end = _raw_string_end(text, index)
            if raw_end is not None:
                _mask_range(masked, index, raw_end)
                index = raw_end
                continue
            verbatim_end = _verbatim_string_end(text, index)
            if verbatim_end is not None:
                _mask_range(masked, index, verbatim_end)
                prefix_start = index - 1
                while prefix_start >= 0 and (
                    text[prefix_start].isalpha()
                    or text[prefix_start] in ("$", "@")
                ):
                    prefix_start -= 1
                prefix = text[prefix_start + 1 : index].lower()
                is_interpolated = prefix in {"$", "$@", "@$"} or (
                    prefix.rstrip("@") in {"f", "fr", "rf"}
                )
                if is_interpolated:
                    _restore_interpolations(text, masked, index, verbatim_end, "{")
                index = verbatim_end
                continue

        triple = text.startswith(quote * 3, index)
        delimiter = quote * 3 if triple else quote
        cursor = index + len(delimiter)
        boundary = text.find("\n", cursor) if not triple else -1
        if boundary != -1:
            # A newline preceded by an odd number of backslashes is escaped:
            # the literal continues on the next line, so keep looking.
            limit = boundary
            while limit != -1:
                run = 0
                scan = limit - 1
                while scan >= index + len(delimiter) and text[scan] == "\\":
                    run += 1
                    scan -= 1
                if run % 2 == 1:
                    limit = text.find("\n", limit + 1)
                else:
                    break
            if limit == -1:
                limit = length
        else:
            limit = length
        while cursor < limit:
            if text[cursor] == "\\":
                cursor += 1
                if cursor < length and text[cursor] == "\n":
                    cursor += 1  # escaped newline: the literal continues
                    continue
                cursor += 1
                continue
            if text.startswith(delimiter, cursor):
                cursor += len(delimiter)
                break
            cursor += 1
        else:
            # An unmatched quote (common in prose comments such as ``don't``)
            # is not a string: leave the whole line untouched instead of
            # letting it swallow code further down the file.
            index = boundary + 1 if boundary != -1 else length
            continue
        _mask_range(masked, index, cursor)
        prefix_start = index - 1
        while prefix_start >= 0 and (
            text[prefix_start].isalpha()
            or text[prefix_start] in ("$", "@")
        ):
            prefix_start -= 1
        prefix = text[prefix_start + 1 : index].lower()
        if quote == "`" or prefix in {"f", "fr", "rf", "$", "$@", "@$"}:
            _restore_interpolations(
                text, masked, index, cursor, "${" if quote == "`" else "{"
            )
        index = cursor
    return "".join(masked)

def is_numeric(value: object) -> TypeGuard[int | float]:
    """Return True if *value* is a finite int or float but NOT a bool.

    Python's ``bool`` is a subclass of ``int``, so ``isinstance(True, int)``
    is ``True``.  Many JSON-derived payloads need to distinguish real numbers
    from booleans; this helper centralises that guard. It is a ``TypeGuard`` so
    callers can narrow a persisted ``object`` and cast it without repeating the
    check.
    """
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    return False


__all__ = [
    "is_numeric",
    "mask_string_literals",
    "read_code_snippet",
    "strip_c_style_comments",
]
