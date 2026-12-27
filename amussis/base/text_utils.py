"""Text-oriented utility helpers split from the main utils facade."""

from __future__ import annotations

import hashlib
import math
import re
import sys
from collections import OrderedDict
from collections.abc import Iterator
from pathlib import Path
from typing import TypeGuard


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", text.lower()).strip("_")


def read_code_snippet(
    filepath: str,
    line: int,
    context: int = 1,
    *,
    project_root: Path | str | None = None,
) -> str | None:
    """Read ±context lines around a line number. Returns formatted string or None."""
    try:
        from amussis.base.project_root import get_project_root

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
        parts.append(_format_code_line(i + 1, line, lines[i]))
    return "\n".join(parts)


def _format_code_line(lineno: int, line: int, text: str) -> str:
    marker = "→" if lineno == line else " "
    if len(text) > 120:
        text = text[:117] + "..."
    return f"    {marker} {lineno:>4} │ {text}"


def _raw_delimiter_end(text: str, quote_index: int) -> tuple[int, str] | None:
    """Return ``(cursor, delimiter)`` for a ``R"delim(`` prefix, else None."""
    cursor = quote_index + 1
    delim_start = cursor
    while cursor < len(text) and text[cursor] not in "()":
        if text[cursor] in " \\\t\n" or cursor - delim_start >= 16:
            return None
        cursor += 1
    if cursor >= len(text) or text[cursor] != "(":
        return None
    return cursor, text[delim_start:cursor]


def _raw_string_end(text: str, quote_index: int) -> int | None:
    """Return end-exclusive index of a C++ raw string starting at ``quote_index``.

    Matches ``R"delim(...)delim"`` where ``R`` sits immediately before the
    quote. The delimiter may be up to 16 characters and must not contain
    spaces, parentheses, or backslashes. Returns ``None`` when the shape does
    not hold so the caller can fall through to ordinary string handling.
    """
    if quote_index == 0 or text[quote_index - 1] != "R":
        return None
    parsed = _raw_delimiter_end(text, quote_index)
    if parsed is None:
        return None
    cursor, delimiter = parsed
    terminator = f"){delimiter}\""
    end = text.find(terminator, cursor + 1)
    if end == -1:
        return None
    return end + len(terminator)

def _verbatim_prefix_start(text: str, quote_index: int) -> int | None:
    """Return the ``@`` index of a verbatim string prefix, else None."""
    prefix_start = quote_index - 1
    if prefix_start < 0:
        return None
    if text[prefix_start] == "@":
        return prefix_start
    if prefix_start >= 1 and text[prefix_start - 1 : prefix_start + 1] == "@$":
        return prefix_start - 1
    return None


def _verbatim_string_end(text: str, quote_index: int) -> int | None:
    """Return end-exclusive index of a C# verbatim/interpolated string.

    Matches ``@"...`` and ``$"..."``/``@$"..."`` (interpolated-verbatim)
    literals. Doubled quotes (``""``) are escaped quotes, newlines are legal,
    and backslashes carry no special meaning. Returns ``None`` when the shape
    does not hold so the caller can fall through to ordinary string handling.
    """
    if _verbatim_prefix_start(text, quote_index) is None:
        return None
    cursor = quote_index + 1
    while cursor < len(text):
        if text[cursor] != '"':
            cursor += 1
            continue
        if cursor + 1 >= len(text) or text[cursor + 1] != '"':
            return cursor + 1
        cursor += 2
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


_STRIP_CACHE_BYTES = 16 * 1024 * 1024
_STRIP_CACHE_ENTRY_OVERHEAD = 96

_strip_cache: OrderedDict[bytes, str] = OrderedDict()
_strip_cache_bytes = 0


def clear_text_caches() -> None:
    """Drop process-wide text caches at a scan boundary.

    ``strip_c_style_comments`` retains stripped results across callers. The
    cache is process-wide by design (the same file text is stripped by several
    language detectors), so a scan boundary is the only place that can know the
    previous pass is over and hand the memory back.
    """
    global _strip_cache_bytes
    _strip_cache.clear()
    _strip_cache_bytes = 0


def _strip_cache_entry_size(digest: bytes, result: str) -> int:
    """Bytes retained by one cache entry (digest + stripped text + overhead)."""
    return sys.getsizeof(digest) + sys.getsizeof(result) + _STRIP_CACHE_ENTRY_OVERHEAD


def _string_literal_end(text: str, quote_index: int) -> int:
    """Return the first index after the quoted literal starting at ``quote_index``."""
    quote = text[quote_index]
    if quote == '"':
        raw_end = _raw_string_end(text, quote_index)
        if raw_end is not None:
            return raw_end
        verbatim_end = _verbatim_string_end(text, quote_index)
        if verbatim_end is not None:
            return verbatim_end
    cursor = quote_index + 1
    length = len(text)
    while cursor < length:
        char = text[cursor]
        if char == "\\" and cursor + 1 < length:
            cursor += 2
            continue
        if char == quote:
            return cursor + 1
        cursor += 1
    return length


def _strip_c_style_comments_uncached(text: str) -> str:
    """Strip comments from one text; see :func:`strip_c_style_comments`."""
    chars = list(text)
    i = 0
    length = len(text)
    while i < length:
        if text[i] in ('"', "'", "`"):
            i = _string_literal_end(text, i)
            continue
        skipped_to = _skip_comment(text, i)
        if skipped_to is None:
            i += 1
            continue
        if skipped_to == -1:
            _mask_range(chars, i, length)
            break
        _mask_range(chars, i, skipped_to)
        i = skipped_to
    return "".join(chars)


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

    Results are cached by a 128-bit digest of the input, so the cache never
    pins the input text: retained bytes count the stripped result only and are
    bounded by ``_STRIP_CACHE_BYTES``. ``clear_text_caches`` empties the cache
    at scan boundaries.
    """
    global _strip_cache_bytes
    digest = hashlib.blake2b(
        text.encode("utf-8", "surrogatepass"), digest_size=16
    ).digest()
    cached = _strip_cache.get(digest)
    if cached is not None:
        _strip_cache.move_to_end(digest)
        return cached

    result = _strip_c_style_comments_uncached(text)
    entry_size = _strip_cache_entry_size(digest, result)
    if entry_size <= _STRIP_CACHE_BYTES:
        _strip_cache[digest] = result
        _strip_cache_bytes += entry_size
        while _strip_cache_bytes > _STRIP_CACHE_BYTES and _strip_cache:
            evicted_digest, evicted_result = _strip_cache.popitem(last=False)
            _strip_cache_bytes -= _strip_cache_entry_size(
                evicted_digest, evicted_result
            )
    return result


def _mask_range(text: list[str], start: int, end: int) -> None:
    """Blank a half-open range while preserving its line structure."""
    for index in range(start, end):
        if text[index] != "\n":
            text[index] = " "

_QUOTE_RE = re.compile(r"[\"'`]")
_NON_NEWLINE_RE = re.compile(r"[^\n]")


def _advance_quotes(matches: Iterator[re.Match[str]], position: int) -> int:
    """Consume quote matches until one starts at or after ``position``."""
    for match in matches:
        if match.start() >= position:
            return match.start()
    return -1


def _mask_span(span: str) -> str:
    """Blank every character except newlines, preserving offsets."""
    if "\n" not in span:
        return " " * len(span)
    return _NON_NEWLINE_RE.sub(" ", span)


def _mask_span_chars(span: str) -> list[str]:
    """Mutable variant of :func:`_mask_span` for interpolation restore."""
    if "\n" not in span:
        return [" "] * len(span)
    return list(_NON_NEWLINE_RE.sub(" ", span))


def _literal_prefix(text: str, quote_index: int) -> str:
    """Return the lower-cased identifier/sigil prefix immediately before a quote."""
    if quote_index == 0:
        return ""
    prefix_start = quote_index - 1
    char = text[prefix_start]
    if not (char.isalpha() or char in ("$", "@")):
        return ""
    while prefix_start >= 0 and (
        text[prefix_start].isalpha() or text[prefix_start] in ("$", "@")
    ):
        prefix_start -= 1
    return text[prefix_start + 1 : quote_index].lower()


def _interpolation_end(source: str, cursor: int, end: int) -> int:
    """Return the index after the matching ``}``, or -1 when unbalanced."""
    depth = 1
    while cursor < end and depth:
        if source[cursor] == "{" and not source.startswith("{{", cursor):
            depth += 1
        elif source[cursor] == "}" and not source.startswith("}}", cursor):
            depth -= 1
        cursor += 1
    return cursor if depth == 0 else -1


def _restore_interpolations_span(
    source: str,
    masked: list[str],
    opener: str,
) -> None:
    """Keep executable ``${...}`` / ``{...}`` expressions visible in masked text."""
    opener_len = len(opener)
    end = len(source)
    index = source.find(opener)
    while index != -1:
        cursor = _interpolation_end(source, index + opener_len, end)
        if cursor == -1:
            index = source.find(opener, index + opener_len)
            continue
        for position in range(index, cursor):
            masked[position] = source[position]
        index = source.find(opener, cursor)

def _should_restore_interpolations(
    quote: str, prefix: str, *, verbatim: bool = False
) -> bool:
    """Return True when a literal's executable interpolation expressions stay visible."""
    if quote == "`" or prefix in {"f", "fr", "rf", "$", "$@", "@$"}:
        return True
    return verbatim and prefix.rstrip("@") in {"f", "fr", "rf"}


def _special_literal_span(
    text: str, index: int, quote: str
) -> tuple[int, str] | None:
    """Return ``(end, masked)`` for a raw or verbatim literal, else None."""
    if quote != '"':
        return None
    raw_end = _raw_string_end(text, index)
    if raw_end is not None:
        return raw_end, _mask_span(text[index:raw_end])
    end = _verbatim_string_end(text, index)
    if end is None:
        return None
    span = text[index:end]
    masked = _mask_span_chars(span)
    prefix = _literal_prefix(text, index)
    if _should_restore_interpolations(quote, prefix, verbatim=True):
        _restore_interpolations_span(span, masked, "{")
    return end, "".join(masked)


def _literal_line_limit(
    text: str, index: int, delimiter_len: int, triple: bool
) -> tuple[int, int]:
    """Return (newline boundary, scan limit) for a quoted literal."""
    length = len(text)
    if triple:
        return -1, length
    boundary = text.find("\n", index + delimiter_len)
    if boundary == -1:
        return -1, length
    limit = boundary
    while limit != -1:
        scan = limit - 1
        while scan >= index + delimiter_len and text[scan] == "\\":
            scan -= 1
        if (limit - 1 - scan) % 2 == 0:
            break
        limit = text.find("\n", limit + 1)
    return boundary, length if limit == -1 else limit


def _scan_literal_end(
    text: str, cursor: int, limit: int, delimiter: str
) -> int | None:
    """Return the index after a closing delimiter, or None when unmatched."""
    delimiter_len = len(delimiter)
    while cursor < limit:
        close = text.find(delimiter, cursor, limit)
        backslash = text.find("\\", cursor, limit if close == -1 else close)
        if backslash == -1:
            if close == -1:
                return None
            return close + delimiter_len
        cursor = backslash + 2
    return None


def _quoted_literal_bounds(text: str, index: int, quote: str) -> tuple[int | None, int]:
    """Return (end, next_search) for a quoted literal at ``index``.

    ``end`` is None when the quote is unmatched; ``next_search`` then points
    at the line after the unmatched quote (or ``len(text)``).
    """
    triple = text.startswith(quote * 3, index)
    delimiter = quote * 3 if triple else quote
    delimiter_len = len(delimiter)
    boundary, limit = _literal_line_limit(text, index, delimiter_len, triple)
    end = _scan_literal_end(text, index + delimiter_len, limit, delimiter)
    if end is None:
        return None, boundary + 1 if boundary != -1 else len(text)
    return end, end


def _mask_quoted_span(text: str, index: int, end: int, quote: str) -> str:
    """Mask one ordinary quoted literal, restoring executable interpolations."""
    span = text[index:end]
    prefix = _literal_prefix(text, index)
    if not _should_restore_interpolations(quote, prefix):
        return _mask_span(span)
    masked = _mask_span_chars(span)
    _restore_interpolations_span(span, masked, "${" if quote == "`" else "{")
    return "".join(masked)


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
    matches = _QUOTE_RE.finditer(text)
    index = _advance_quotes(matches, 0)
    if index < 0:
        return text

    parts: list[str] = []
    last = 0
    while index >= 0:
        quote = text[index]
        special = _special_literal_span(text, index, quote)
        if special is not None:
            special_end, masked = special
            parts.append(text[last:index])
            parts.append(masked)
            last = special_end
            index = _advance_quotes(matches, special_end)
            continue

        literal_end, next_search = _quoted_literal_bounds(text, index, quote)
        if literal_end is None:
            index = _advance_quotes(matches, next_search)
            continue
        parts.append(text[last:index])
        parts.append(_mask_quoted_span(text, index, literal_end, quote))
        last = literal_end
        index = _advance_quotes(matches, literal_end)

    parts.append(text[last:])
    return "".join(parts)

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
    "clear_text_caches",
    "is_numeric",
    "mask_string_literals",
    "read_code_snippet",
    "slugify",
    "strip_c_style_comments",
]
