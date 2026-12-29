"""Shared text-parsing and function-record helpers for language plugins."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

from amussis.base.discovery.file_paths import resolve_path
from amussis.engine.detectors.base import FunctionInfo


def _skip_block_comment(content: str, index: int) -> int:
    length = len(content)
    i = index
    while i + 1 < length:
        if content[i] == "*" and content[i + 1] == "/":
            return i + 2
        i += 1
    return i


def _skip_line_comment(content: str, index: int) -> int:
    i = index
    length = len(content)
    while i < length and content[i] != "\n":
        i += 1
    return i


def _skip_quoted_string(content: str, start: int, quote: str) -> int:
    length = len(content)
    i = start
    while i < length:
        ch = content[i]
        if ch == "\\":
            i += 2
            continue
        if ch == quote:
            return i + 1
        i += 1
    return i


def _skip_comment(content: str, index: int) -> int | None:
    if content[index] != "/" or index + 1 >= len(content):
        return None
    next_char = content[index + 1]
    if next_char == "*":
        return _skip_block_comment(content, index + 2)
    if next_char == "/":
        return _skip_line_comment(content, index + 2)
    return None


def find_matching_brace(content: str, open_pos: int) -> int | None:
    """Return index of matching '}' for a '{' at ``open_pos``."""
    depth = 0
    i = open_pos
    length = len(content)
    while i < length:
        ch = content[i]
        if ch in ("'", '"'):
            i = _skip_quoted_string(content, i + 1, ch)
            continue
        next_index = _skip_comment(content, i) if ch == "/" else None
        if next_index is not None:
            i = next_index
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return None


def collapse_body_lines(text: str) -> str:
    """Strip indentation from every line and drop blank lines."""
    return "\n".join(line.strip() for line in text.splitlines() if line.strip())


def iter_param_tokens(raw_params: str) -> Iterator[str]:
    """Yield comma-separated parameter chunks with default values removed."""
    for chunk in raw_params.split(","):
        token = chunk.strip().split("=")[0].strip()
        if token:
            yield token


def body_digest(normalized: str, size: int | None) -> str:
    """Return the md5 hex digest of a normalized body, truncated to ``size`` chars.

    ``size=None`` keeps the full 32-character digest.
    """
    digest = hashlib.md5(
        normalized.encode("utf-8"),
        usedforsecurity=False,
    ).hexdigest()
    return digest if size is None else digest[:size]


def make_function_info(
    *,
    name: str,
    file: str,
    start_line: int,
    end_line: int,
    body: str,
    normalized: str,
    body_hash: str,
    params: list[str],
) -> FunctionInfo:
    """Build a FunctionInfo whose loc spans the start and end lines."""
    return FunctionInfo(
        name=name,
        file=file,
        line=start_line,
        end_line=end_line,
        loc=max(1, end_line - start_line + 1),
        body=body,
        normalized=normalized,
        body_hash=body_hash,
        params=params,
    )


_PARAM_OPEN_CHARS = frozenset("<([{")
_PARAM_CLOSE_CHARS = frozenset(">)]}")


def split_params_top_level(param_str: str) -> list[str]:
    """Split a parameter list on commas at zero bracket depth.

    All bracket kinds share one depth counter, so nested generics and
    function-pointer parentheses stay in a single part and an unmatched
    closer cannot drive the depth below zero. Parts keep their whitespace.
    """
    parts: list[str] = []
    current: list[str] = []
    depth = 0
    for ch in param_str:
        if ch in _PARAM_OPEN_CHARS:
            depth += 1
        elif ch in _PARAM_CLOSE_CHARS:
            depth = max(0, depth - 1)
        elif ch == "," and depth == 0:
            parts.append("".join(current))
            current = []
            continue
        current.append(ch)
    if current:
        parts.append("".join(current))
    return parts


def iter_unquoted_chars(content: str, start_pos: int) -> Iterator[tuple[int, str]]:
    """Yield ``(index, char)`` for code positions outside string literals.

    Opening and closing quotes and everything inside a string literal are
    skipped, so terminator scans cannot match punctuation inside a string.
    """
    in_string: str | None = None
    escaped = False
    for index in range(start_pos, len(content)):
        char = content[index]
        if in_string is not None:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == in_string:
                in_string = None
            continue
        if char in ("'", '"'):
            in_string = char
            continue
        yield index, char


def read_source_text(
    filepath: str, resolve: Callable[[str], str] = resolve_path
) -> tuple[str, str] | None:
    """Resolve and read one source file, or return None when unreadable.

    The resolved path is returned so extractors store it on each record
    without resolving the same file again inside the match loop.
    """
    try:
        resolved = resolve(filepath)
        return resolved, Path(resolved).read_text(errors="replace")
    except OSError:
        return None


def make_extracted_function(
    *,
    name: str,
    file: str,
    start_line: int,
    end_line: int,
    body: str,
    normalized: str,
    params: list[str],
    digest_size: int | None,
) -> FunctionInfo:
    """Build a FunctionInfo and its body digest from one matched declaration."""
    return make_function_info(
        name=name,
        file=file,
        start_line=start_line,
        end_line=end_line,
        body=body,
        normalized=normalized,
        body_hash=body_digest(normalized, size=digest_size),
        params=params,
    )


def extracted_function(
    content: str,
    start: int,
    end: int,
    *,
    name: str,
    file: str,
    params: list[str],
    normalize: Callable[[str], str],
    digest_size: int | None,
) -> FunctionInfo:
    """Build FunctionInfo for the declaration span ``[start, end]`` in *content*."""
    body = content[start : end + 1]
    return make_extracted_function(
        name=name,
        file=file,
        start_line=content.count("\n", 0, start) + 1,
        end_line=content.count("\n", 0, end) + 1,
        body=body,
        normalized=normalize(body),
        params=params,
        digest_size=digest_size,
    )


def extract_functions_from_files(
    filepaths: Iterable[str],
    extract_one: Callable[[str], list[FunctionInfo]],
) -> list[FunctionInfo]:
    """Run one file extractor over *filepaths*, preserving file order."""
    functions: list[FunctionInfo] = []
    for filepath in filepaths:
        functions.extend(extract_one(filepath))
    return functions


def extract_functions_from_directory(
    path: Path,
    find_files: Callable[[Path], list[str]],
    extract_one: Callable[[str], list[FunctionInfo]],
) -> list[FunctionInfo]:
    """Find source files below *path* and extract their functions in order."""
    return extract_functions_from_files(find_files(path), extract_one)


__all__ = [
    "body_digest",
    "collapse_body_lines",
    "extract_functions_from_directory",
    "extract_functions_from_files",
    "extracted_function",
    "find_matching_brace",
    "iter_param_tokens",
    "iter_unquoted_chars",
    "make_extracted_function",
    "make_function_info",
    "read_source_text",
    "split_params_top_level",
]
