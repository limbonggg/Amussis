"""C/C++ file discovery and function extraction scaffolds."""

from __future__ import annotations

import re
from os import PathLike
from pathlib import Path

from amussis.base.discovery.file_paths import resolve_path
from amussis.base.discovery.source import SourceDiscoveryOptions, find_source_files
from amussis.engine.detectors.base import FunctionInfo
from amussis.languages._framework.base.parse_helpers import (
    collapse_body_lines,
    extract_functions_from_files,
    extracted_function,
    find_matching_brace,
    read_source_text,
    split_params_top_level,
)

CXX_SOURCE_EXTENSIONS = (".c", ".cc", ".cpp", ".cxx")
CXX_HEADER_EXTENSIONS = (
    ".h",
    ".hh",
    ".hpp",
    ".hxx",
    ".ipp",
    ".inl",
    ".tpp",
    ".txx",
    ".tcc",
)
CXX_EXTENSIONS = [*CXX_SOURCE_EXTENSIONS, *CXX_HEADER_EXTENSIONS]
CXX_FILE_EXCLUSIONS = [
    "build",
    "cmake-build-debug",
    "cmake-build-release",
    ".git",
    "node_modules",
]

_FUNC_DECL_RE = re.compile(
    r"(?:(?:^)|(?<=[;}\n]))\s*"
    r"(?:(?:inline|static|constexpr|virtual|explicit|friend|extern|typename)\s+)*"
    r"(?>(?:[A-Za-z_~]\w*(?:::[A-Za-z_~]\w*)*(?:<[^;{}()]+>)?[\s*&:]+)+)"
    r"([A-Za-z_~]\w*(?:::[A-Za-z_~]\w*)*)\s*"
    r"\(([^()]*)\)\s*"
    r"(?:const\s*)?"
    r"(?:noexcept(?:\([^)]*\))?\s*)?"
    r"(?:->\s*[^;{]+)?"
    r"\{",
    re.MULTILINE,
)
_COMMENT_BLOCK_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_COMMENT_LINE_RE = re.compile(r"//.*?$", re.MULTILINE)


def find_cxx_files(path: Path | str) -> list[str]:
    """Find C/C++ source files under a path."""
    return find_source_files(
        path,
        CXX_EXTENSIONS,
        SourceDiscoveryOptions(exclusions=tuple(CXX_FILE_EXCLUSIONS)),
    )


def _extract_params(param_str: str) -> list[str]:
    params: list[str] = []
    for raw in split_params_top_level(param_str):
        token = raw.strip().split("=")[0].strip()
        if not token:
            continue
        parts = [
            part for part in token.replace("&", " ").replace("*", " ").split() if part
        ]
        if not parts:
            continue
        name = parts[-1]
        if re.fullmatch(r"[A-Za-z_]\w*", name):
            params.append(name)
    return params


def normalize_cxx_body(body: str) -> str:
    """Normalize a C/C++ function body for duplicate detection."""
    no_comments = _COMMENT_LINE_RE.sub("", _COMMENT_BLOCK_RE.sub("", body))
    return collapse_body_lines(no_comments)


def extract_cxx_functions(filepath: str) -> list[FunctionInfo]:
    """Extract C/C++ free and qualified function definitions from one file."""
    source = read_source_text(filepath, resolve_path)
    if source is None:
        return []
    resolved, content = source

    functions: list[FunctionInfo] = []
    for match in _FUNC_DECL_RE.finditer(content):
        name = match.group(1).split("::")[-1]
        start = match.start()
        open_pos = match.end() - 1
        end = find_matching_brace(content, open_pos)
        if end is None:
            continue
        functions.append(
            extracted_function(
                content,
                start,
                end,
                name=name,
                file=resolved,
                params=_extract_params(match.group(2)),
                normalize=normalize_cxx_body,
                digest_size=None,
            )
        )

    return functions


def extract_all_cxx_functions(
    path_or_files: Path | str | PathLike[str] | list[str],
) -> list[FunctionInfo]:
    """Extract C/C++ functions from either a scan root or an explicit file list."""
    if isinstance(path_or_files, (Path, str, PathLike)):
        file_list = find_cxx_files(Path(path_or_files))
    else:
        file_list = list(path_or_files)
    return extract_functions_from_files(file_list, extract_cxx_functions)
