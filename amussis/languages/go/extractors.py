"""Go function extraction: regex-based with brace-depth tracking.

Originally contributed by tinker495 (KyuSeok Jung) in PR #128.
"""

from __future__ import annotations

import re
from pathlib import Path

from amussis.base.discovery.file_paths import resolve_path

from amussis.base.discovery.source import SourceDiscoveryOptions, find_source_files
from amussis.engine.detectors.base import FunctionInfo
from amussis.languages._framework.base.parse_helpers import (
    extract_functions_from_directory,
    extracted_function,
    read_source_text,
)

GO_FILE_EXCLUSIONS = ["vendor", "testdata", ".git", "node_modules"]

_FUNC_DECL_RE = re.compile(
    r"(?m)^func\s+"
    r"(?:\(\s*\w+\s+\*?\w+(?:\[[\w,\s]+\])?\s*\)\s*)?"
    r"(\w+)"
    r"(?:\[[\w,\s~|]+\])?"
    r"\s*\("
)


def find_go_files(path: Path | str) -> list[str]:
    """Find Go source files under path."""
    return find_source_files(
        path,
        [".go"],
        SourceDiscoveryOptions(exclusions=tuple(GO_FILE_EXCLUSIONS)),
    )


def _find_matching_brace(content: str, open_pos: int) -> int | None:
    """Find closing brace for a Go function body with string/comment awareness."""
    depth = 0
    i = open_pos
    length = len(content)
    while i < length:
        ch = content[i]

        if ch == '`':
            i += 1
            while i < length and content[i] != '`':
                i += 1
            i += 1
            continue

        if ch == '/' and i + 1 < length and content[i + 1] == '*':
            i += 2
            while i + 1 < length:
                if content[i] == '*' and content[i + 1] == '/':
                    i += 2
                    break
                i += 1
            else:
                i += 1
            continue

        if ch == '/' and i + 1 < length and content[i + 1] == '/':
            while i < length and content[i] != '\n':
                i += 1
            continue

        if ch == '"':
            i += 1
            while i < length:
                c = content[i]
                if c == '\\':
                    i += 2
                    continue
                if c == '"':
                    break
                i += 1
            i += 1
            continue

        if ch == "'":
            i += 1
            while i < length:
                c = content[i]
                if c == '\\':
                    i += 2
                    continue
                if c == "'":
                    break
                i += 1
            i += 1
            continue

        if ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                return i

        i += 1
    return None


def normalize_go_body(body: str) -> str:
    """Strip comments, blank lines, and logging for duplicate detection."""
    lines: list[str] = []
    for raw_line in body.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        if stripped.startswith("//"):
            continue
        if re.match(r"^\s*(?:log\.\w+|fmt\.Print)", stripped):
            continue
        lines.append(stripped)
    return "\n".join(lines)


def _skip_backtick_string(content: str, pos: int) -> int:
    i = pos + 1
    length = len(content)
    while i < length and content[i] != '`':
        i += 1
    return i + 1


def _skip_quoted_string(content: str, pos: int, quote: str) -> int:
    i = pos + 1
    length = len(content)
    while i < length:
        if content[i] == '\\':
            i += 2
            continue
        if content[i] == quote:
            break
        i += 1
    return i + 1


def _skip_line_comment(content: str, pos: int) -> int:
    i = pos
    length = len(content)
    while i < length and content[i] != '\n':
        i += 1
    return i


def _skip_block_comment(content: str, pos: int) -> int:
    i = pos + 2
    length = len(content)
    while i + 1 < length:
        if content[i] == '*' and content[i + 1] == '/':
            return i + 2
        i += 1
    return i + 1


def _skip_go_trivia(content: str, pos: int) -> int | None:
    """Return the index after a string or comment starting at *pos*, if any."""
    ch = content[pos]
    length = len(content)
    if ch == '`':
        return _skip_backtick_string(content, pos)
    if ch == '"':
        return _skip_quoted_string(content, pos, '"')
    if ch == '/' and pos + 1 < length:
        following = content[pos + 1]
        if following == '/':
            return _skip_line_comment(content, pos)
        if following == '*':
            return _skip_block_comment(content, pos)
    return None


def _is_body_opening_brace(content: str, pos: int, paren_depth: int) -> bool:
    if paren_depth != 0 or content[pos] != '{':
        return False
    prev = content[pos - 1] if pos > 0 else ' '
    return not prev.isalnum() and prev != '_'


def _find_body_brace(content: str, pos: int) -> int | None:
    """Find the body-opening '{' after a Go func signature, skipping return types.

    Handles return types like ``map[string]struct{}`` that contain braces
    before the actual function body.  The body-opening brace in Go is always
    preceded by whitespace, while type-literal braces (``struct{}``,
    ``interface{}``) are preceded by an identifier character.
    """
    paren_depth = 1
    i = pos
    length = len(content)
    while i < length:
        skipped_to = _skip_go_trivia(content, i)
        if skipped_to is not None:
            i = skipped_to
            continue
        ch = content[i]
        if ch == '(':
            paren_depth += 1
        elif ch == ')':
            paren_depth -= 1
        elif _is_body_opening_brace(content, i, paren_depth):
            return i
        i += 1
    return None


def _balanced_paren_end(content: str, open_paren: int) -> int | None:
    depth = 0
    i = open_paren
    length = len(content)
    while i < length:
        ch = content[i]
        if ch == '(':
            depth += 1
        elif ch == ')':
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return None


def _param_name(chunk: str) -> str | None:
    token = chunk.strip()
    if not token:
        return None
    parts = token.split()
    if not parts:
        return None
    param_name = parts[0]
    if not re.fullmatch(r"[A-Za-z_]\w*", param_name):
        return None
    return param_name


def _extract_params(content: str, open_paren: int) -> list[str]:
    """Extract parameter names from the first balanced (...) starting at open_paren."""
    close_paren = _balanced_paren_end(content, open_paren)
    if close_paren is None:
        return []
    raw_params = content[open_paren + 1 : close_paren]
    params: list[str] = []
    for chunk in raw_params.split(","):
        name = _param_name(chunk)
        if name is not None:
            params.append(name)
    return params


def extract_go_functions(filepath: str) -> list[FunctionInfo]:
    """Extract Go functions/methods from one file."""
    source = read_source_text(filepath, resolve_path)
    if source is None:
        return []
    resolved, content = source

    functions: list[FunctionInfo] = []
    for match in _FUNC_DECL_RE.finditer(content):
        name = match.group(1)
        start = match.start()

        brace_pos = _find_body_brace(content, match.end())
        if brace_pos is None:
            continue

        end = _find_matching_brace(content, brace_pos)
        if end is None:
            continue

        functions.append(
            extracted_function(
                content,
                start,
                end,
                name=name,
                file=resolved,
                params=_extract_params(content, match.end() - 1),
                normalize=normalize_go_body,
                digest_size=12,
            )
        )

    return functions


def extract_functions(path: Path) -> list[FunctionInfo]:
    """Extract all Go functions below a directory path."""
    return extract_functions_from_directory(path, find_go_files, extract_go_functions)
