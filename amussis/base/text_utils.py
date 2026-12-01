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


def _consume_escaped_char(text: str, index: int, out: list[str]) -> int | None:
    if text[index] != "\\" or index + 1 >= len(text):
        return None
    out.append(text[index : index + 2])
    return index + 2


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
    """Strip // and /* */ comments while preserving string literals."""
    result: list[str] = []
    i = 0
    in_str = None
    while i < len(text):
        ch = text[i]
        if in_str:
            escaped_next = _consume_escaped_char(text, i, result)
            if escaped_next is not None:
                i = escaped_next
                continue
            if ch == in_str:
                in_str = None
            result.append(ch)
            i += 1
            continue

        if ch in ('"', "'", "`"):
            in_str = ch
            result.append(ch)
            i += 1
            continue

        skipped_to = _skip_comment(text, i)
        if skipped_to is not None:
            if skipped_to == -1:
                break
            i = skipped_to
            continue

        result.append(ch)
        i += 1
    return "".join(result)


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
    for single, double, backtick, and triple-quoted strings. Comments are left
    alone: the generic security detector already skips comment-only lines, and
    masking ``//``/``#`` here would misparse floor division and private fields.
    """
    masked = list(text)
    length = len(text)
    index = 0
    while index < length:
        quote = text[index]
        if quote not in ("'", '"', "`"):
            index += 1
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
        while prefix_start >= 0 and text[prefix_start].isalpha():
            prefix_start -= 1
        prefix = text[prefix_start + 1 : index].lower()
        if quote == "`" or prefix.lower() in {"f", "fr", "rf"}:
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
