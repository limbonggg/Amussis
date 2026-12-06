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


def _strip_c_style_comments_uncached(text: str) -> str:
    """Strip comments from one text; see :func:`strip_c_style_comments`."""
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
        depth = 1
        cursor = index + opener_len
        while cursor < end and depth:
            if source[cursor] == "{" and not source.startswith("{{", cursor):
                depth += 1
            elif source[cursor] == "}" and not source.startswith("}}", cursor):
                depth -= 1
            cursor += 1
        if depth == 0:
            for position in range(index, cursor):
                masked[position] = source[position]
            index = source.find(opener, cursor)
        else:
            index = source.find(opener, index + opener_len)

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
    length = len(text)
    matches = _QUOTE_RE.finditer(text)
    index = _advance_quotes(matches, 0)
    if index < 0:
        return text

    # Assemble untouched and masked spans instead of materialising the whole
    # file as a list of characters: the old loop paid one Python iteration per
    # character even for prose and whitespace. Only literal spans are rewritten.
    parts: list[str] = []
    last = 0
    while index >= 0:
        quote = text[index]

        if quote == '"':
            raw_end = _raw_string_end(text, index)
            if raw_end is not None:
                parts.append(text[last:index])
                parts.append(_mask_span(text[index:raw_end]))
                last = raw_end
                index = _advance_quotes(matches, raw_end)
                continue
            verbatim_end = _verbatim_string_end(text, index)
            if verbatim_end is not None:
                span = text[index:verbatim_end]
                masked_span = _mask_span_chars(span)
                prefix = _literal_prefix(text, index)
                if prefix in {"$", "$@", "@$"} or prefix.rstrip("@") in {
                    "f",
                    "fr",
                    "rf",
                }:
                    _restore_interpolations_span(span, masked_span, "{")
                parts.append(text[last:index])
                parts.append("".join(masked_span))
                last = verbatim_end
                index = _advance_quotes(matches, verbatim_end)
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
            close = text.find(delimiter, cursor, limit)
            backslash = text.find(
                "\\", cursor, limit if close == -1 else close
            )
            if backslash == -1:
                if close == -1:
                    cursor = limit
                    continue  # loop exits; the while-else marks it unmatched
                cursor = close + len(delimiter)
                break
            cursor = backslash + 1
            if cursor < length and text[cursor] == "\n":
                cursor += 1  # escaped newline: the literal continues
                continue
            cursor += 1
        else:
            # An unmatched quote (common in prose comments such as ``don't``)
            # is not a string: leave the whole line untouched instead of
            # letting it swallow code further down the file.
            index = _advance_quotes(matches, boundary + 1 if boundary != -1 else length)
            continue

        span = text[index:cursor]
        prefix = _literal_prefix(text, index)
        parts.append(text[last:index])
        if quote == "`" or prefix in {"f", "fr", "rf", "$", "$@", "@$"}:
            masked_span = _mask_span_chars(span)
            _restore_interpolations_span(
                span, masked_span, "${" if quote == "`" else "{"
            )
            parts.append("".join(masked_span))
        else:
            parts.append(_mask_span(span))
        last = cursor
        index = _advance_quotes(matches, cursor)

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
