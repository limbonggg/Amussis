"""TypeScript function extraction and normalization helpers."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import NamedTuple

from amussis.base.discovery.paths import get_project_root
from amussis.base.discovery.source import find_ts_and_tsx_files
from amussis.engine.detectors.base import FunctionInfo
from amussis.languages._framework.base.parse_helpers import (
    body_digest,
    make_function_info,
    split_params_top_level,
)

logger = logging.getLogger(__name__)

_TS_FUNCTION_RE = re.compile(
    r"^(?:export\s+)?(?:"
    r"(?:function\s+(\w+))|"
    r"(?:const\s+(\w+)\s*(?::\s*[^=]+?)?\s*=\s*[^;{]*?=>)|"
    r"(?:const\s+(\w+)\s*(?::\s*[^=]+?)?\s*=\s*function)"
    r")"
)


class _TsLineSpan(NamedTuple):
    """Inclusive line span of one TS function body."""

    start: int
    end: int


def _paren_step(
    ch: str, depth: int, start: int, idx: int
) -> tuple[int, int, int | None]:
    """Advance parenthesis scanning; return (depth, start, end_index_or_None)."""
    if ch == "(":
        new_start = idx if depth == 0 else start
        return depth + 1, new_start, None
    if ch != ")":
        return depth, start, None
    depth -= 1
    if depth == 0:
        return depth, start, idx
    return depth, start, None


def _paren_span(sig: str) -> tuple[int, int]:
    depth = 0
    start = -1
    for idx, ch in enumerate(sig):
        depth, start, end = _paren_step(ch, depth, start, idx)
        if end is not None:
            return start, end
    return start, -1


def _arrow_param(sig: str) -> list[str]:
    match = re.search(r"=\s*(\w+)\s*=>", sig)
    if match:
        return [match.group(1)]
    return []


def _destructured_params(inner: str) -> list[str] | None:
    if not inner.startswith("{"):
        return None
    brace_end = inner.find("}")
    if brace_end > 0:
        return _parse_param_names(inner[1:brace_end])
    return None


def _extract_ts_params(sig: str) -> list[str]:
    """Extract parameter names from a TS function signature string."""
    start, end = _paren_span(sig)
    if start < 0 or end < 0:
        return _arrow_param(sig)

    param_str = sig[start + 1 : end]
    if not param_str.strip():
        return []

    destructured = _destructured_params(param_str.strip())
    if destructured is not None:
        return destructured

    return _parse_param_names(param_str)


def _param_token_name(token: str) -> str | None:
    token = token.strip()
    if not token:
        return None
    if token.startswith("..."):
        token = token[3:]
    name = re.split(r"[?:=]", token)[0].strip()
    if name and name.isidentifier():
        return name
    return None


def _parse_param_names(param_str: str) -> list[str]:
    """Parse comma-separated param names stripping types/defaults/rest syntax."""
    names: list[str] = []
    for token in split_params_top_level(param_str):
        name = _param_token_name(token)
        if name:
            names.append(name)
    return names


def _find_function_end(lines: list[str], start_line: int) -> tuple[bool, int]:
    """Return (found_open_brace, end_line_index) for a function body."""
    brace_depth = 0
    found_open = False
    line_idx = start_line
    while line_idx < len(lines):
        line = lines[line_idx]
        char_idx = 0
        while char_idx < len(line):
            ch = line[char_idx]
            if ch in ('"', "'", "`"):
                quote = ch
                char_idx += 1
                while char_idx < len(line):
                    if line[char_idx] == "\\":
                        char_idx += 2
                        continue
                    if line[char_idx] == quote:
                        break
                    char_idx += 1
            elif ch == "/" and char_idx + 1 < len(line) and line[char_idx + 1] == "/":
                break
            elif ch == "{":
                brace_depth += 1
                found_open = True
            elif ch == "}":
                brace_depth -= 1
            char_idx += 1
        if found_open and brace_depth <= 0:
            break
        line_idx += 1

    return found_open, line_idx


def _extract_signature(lines: list[str], start_line: int, end_line: int) -> str:
    sig_lines = []
    for line_idx in range(start_line, end_line + 1):
        sig_lines.append(lines[line_idx])
        if "{" in lines[line_idx]:
            break
    return "\n".join(sig_lines)


def _match_ts_function_name(line: str) -> str | None:
    match = _TS_FUNCTION_RE.match(line.strip())
    if not match:
        return None
    for group in match.groups():
        if group:
            return group
    return None


def _build_ts_function(
    filepath: str,
    lines: list[str],
    span: _TsLineSpan,
    name: str,
) -> FunctionInfo | None:
    body_lines = lines[span.start : span.end + 1]
    body = "\n".join(body_lines)
    normalized = normalize_ts_body(body)
    if len(normalized.splitlines()) < 3:
        return None
    sig = _extract_signature(lines, span.start, span.end)
    params = _extract_ts_params(sig)
    return make_function_info(
        name=name,
        file=filepath,
        start_line=span.start + 1,
        end_line=span.end + 1,
        body=body,
        normalized=normalized,
        body_hash=body_digest(normalized, size=None),
        params=params,
    )


def extract_ts_functions(filepath: str) -> list[FunctionInfo]:
    """Extract function/component bodies from a TS/TSX file."""
    p = Path(filepath) if Path(filepath).is_absolute() else get_project_root() / filepath
    try:
        content = p.read_text()
    except (OSError, UnicodeDecodeError) as exc:
        logger.debug(
            "Skipping unreadable TS file %s in function extraction: %s",
            filepath,
            exc,
        )
        return []

    lines = content.splitlines()
    functions: list[FunctionInfo] = []
    line_idx = 0
    while line_idx < len(lines):
        name = _match_ts_function_name(lines[line_idx])
        if not name:
            line_idx += 1
            continue

        found_open, end_line = _find_function_end(lines, line_idx)
        if found_open and end_line > line_idx:
            info = _build_ts_function(
                filepath,
                lines,
                _TsLineSpan(line_idx, end_line),
                name,
            )
            if info is not None:
                functions.append(info)
            line_idx = end_line + 1
            continue

        line_idx += 1

    return functions


def normalize_ts_body(body: str) -> str:
    """Normalize a TS/TSX function body for comparison."""
    lines = body.splitlines()
    normalized = []
    for line in lines:
        stripped = line.strip()
        if (
            not stripped
            or stripped.startswith("//")
            or stripped.startswith("/*")
            or stripped.startswith("*")
        ):
            continue
        if "console." in stripped:
            continue
        normalized.append(stripped)
    return "\n".join(normalized)


def extract_all_ts_functions(path: Path) -> list[FunctionInfo]:
    """Extract all TypeScript functions for duplicate detection."""
    functions: list[FunctionInfo] = []
    for filepath in find_ts_and_tsx_files(path):
        if "node_modules" in filepath or ".d.ts" in filepath:
            continue
        functions.extend(extract_ts_functions(filepath))
    return functions


__all__ = [
    "_extract_ts_params",
    "_parse_param_names",
    "extract_all_ts_functions",
    "extract_ts_functions",
    "normalize_ts_body",
]
