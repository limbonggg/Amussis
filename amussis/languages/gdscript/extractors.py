"""GDScript extraction: function parsing and file discovery."""

from __future__ import annotations

import re
from pathlib import Path

from amussis.base.discovery.file_paths import resolve_path

from amussis.base.discovery.source import SourceDiscoveryOptions, find_source_files
from amussis.engine.detectors.base import FunctionInfo
from amussis.languages._framework.base.parse_helpers import (
    body_digest,
    collapse_body_lines,
    iter_param_tokens,
    make_function_info,
)

GDSCRIPT_FILE_EXCLUSIONS = [
    ".godot",
    ".import",
    ".mono",
    ".git",
    "node_modules",
]
_FUNC_DECL_RE = re.compile(r"(?m)^([ \t]*)func\s+([A-Za-z_]\w*)\s*\(([^)]*)\)\s*:")
_COMMENT_RE = re.compile(r"(?m)#.*$")


def find_gdscript_files(path: Path | str) -> list[str]:
    """Find GDScript files under path."""
    return find_source_files(
        path,
        [".gd"],
        SourceDiscoveryOptions(exclusions=tuple(GDSCRIPT_FILE_EXCLUSIONS)),
    )


def _extract_params(raw_params: str) -> list[str]:
    names: list[str] = []
    for token in iter_param_tokens(raw_params):
        token = token.split(":")[0].strip()
        if token and re.fullmatch(r"[A-Za-z_]\w*", token):
            names.append(token)
    return names


def _normalize_body(body: str) -> str:
    return collapse_body_lines(_COMMENT_RE.sub("", body))


def _indent_width(line: str) -> int:
    """Visual indentation of a line, counting a tab as four columns."""
    prefix = line[: len(line) - len(line.lstrip(" \t"))]
    return len(prefix.expandtabs(4))


def _block_end_line(lines: list[str], start_index: int, base_indent: int) -> int:
    idx = start_index + 1
    while idx < len(lines):
        line = lines[idx]
        if not line.strip():
            idx += 1
            continue
        if _indent_width(line) <= base_indent:
            break
        idx += 1
    return max(start_index, idx - 1)


def extract_gdscript_functions(filepath: str) -> list[FunctionInfo]:
    """Extract GDScript functions from one file."""
    try:
        content = Path(resolve_path(filepath)).read_text(errors="replace")
    except OSError:
        return []
    lines = content.splitlines()
    functions: list[FunctionInfo] = []

    for match in _FUNC_DECL_RE.finditer(content):
        func_offset = match.start() + len(match.group(1))
        indent = _indent_width(match.group(1))
        name = match.group(2)
        params = _extract_params(match.group(3))
        start_line = content.count("\n", 0, func_offset) + 1
        start_index = start_line - 1
        end_index = _block_end_line(lines, start_index, indent)
        end_line = end_index + 1
        body = "\n".join(lines[start_index : end_index + 1])
        normalized = _normalize_body(body)
        functions.append(
            make_function_info(
                name=name,
                file=resolve_path(filepath),
                start_line=start_line,
                end_line=end_line,
                body=body,
                normalized=normalized,
                body_hash=body_digest(normalized, size=12),
                params=params,
            )
        )
    return functions


def extract_functions(path: Path) -> list[FunctionInfo]:
    """Extract all GDScript functions below a directory path."""
    functions: list[FunctionInfo] = []
    for filepath in find_gdscript_files(path):
        functions.extend(extract_gdscript_functions(filepath))
    return functions
