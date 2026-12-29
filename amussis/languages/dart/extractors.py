"""Dart extraction: function parsing and file discovery."""

from __future__ import annotations

import re
from pathlib import Path

from amussis.base.discovery.file_paths import resolve_path

from amussis.base.discovery.source import SourceDiscoveryOptions, find_source_files
from amussis.base.text_utils import strip_c_style_comments
from amussis.engine.detectors.base import FunctionInfo
from amussis.languages._framework.base.parse_helpers import (
    collapse_body_lines,
    extract_functions_from_directory,
    extracted_function,
    find_matching_brace,
    iter_param_tokens,
    iter_unquoted_chars,
    read_source_text,
)

DART_FILE_EXCLUSIONS = ["build", ".dart_tool", ".fvm", ".git", "node_modules"]

_FUNC_DECL_RE = re.compile(
    r"(?m)^[ \t]*"
    # An annotation is ``@name`` or ``@name(args)`` and must never consume
    # past its own argument list: a ``\s``-and-``\w`` class here swallowed
    # a same-line ``void f()`` into the annotation and lost the function.
    # Generic arguments and one level of nested parentheses (``@Foo(Bar())``,
    # ``@JsonKey(converters: [Conv()])``) stay inside the annotation.
    r"(?:@[\w.]++(?:<[^<>()]*>)?"
    r"(?:\((?:[^()]++|\([^()]*\))*\))?[ \t]*+)*"
    r"(?:(?:external|static|final|const|factory|late|required|covariant)\s++)*"
    r"(?:[A-Za-z_]\w*(?:<[^>{}]+>)?\??\s++)?"
    r"([A-Za-z_]\w*)\s*+\(([^)]*)\)\s*+(?:async\s*+)?(=>|\{)"
)
_KEYWORDS = {"if", "for", "while", "switch", "catch", "return"}


def find_dart_files(path: Path | str) -> list[str]:
    """Find Dart source files under path."""
    return find_source_files(
        path,
        [".dart"],
        SourceDiscoveryOptions(exclusions=tuple(DART_FILE_EXCLUSIONS)),
    )


def _find_statement_end(content: str, start_pos: int) -> int | None:
    for i, ch in iter_unquoted_chars(content, start_pos):
        if ch == ";":
            return i
    return None


def _is_wrapped_param_token(name: str) -> bool:
    return name.startswith(("{", "[")) or name.endswith(("}", "]"))


def _param_name_from_token(token: str) -> str | None:
    parts = [part for part in token.split() if part]
    if not parts:
        return None
    name = parts[-1].strip()
    if _is_wrapped_param_token(name):
        return None
    if name.startswith("@"):
        name = name[1:]
    return name if re.fullmatch(r"[A-Za-z_]\w*", name) else None


def _extract_params(raw_params: str) -> list[str]:
    names: list[str] = []
    for token in iter_param_tokens(raw_params):
        name = _param_name_from_token(token)
        if name is not None:
            names.append(name)
    return names


def _normalize_body(body: str) -> str:
    return collapse_body_lines(strip_c_style_comments(body))


def extract_dart_functions(filepath: str) -> list[FunctionInfo]:
    """Extract Dart functions/methods from one file."""
    source = read_source_text(filepath, resolve_path)
    if source is None:
        return []
    resolved, content = source

    functions: list[FunctionInfo] = []
    for match in _FUNC_DECL_RE.finditer(content):
        name = match.group(1)
        if name in _KEYWORDS:
            continue
        params = _extract_params(match.group(2))
        body_kind = match.group(3)
        start = match.start()

        if body_kind == "{":
            open_pos = match.end() - 1
            end = find_matching_brace(content, open_pos)
        else:
            end = _find_statement_end(content, match.end())
        if end is None:
            continue
        functions.append(
            extracted_function(
                content,
                start,
                end,
                name=name,
                file=resolved,
                params=params,
                normalize=_normalize_body,
                digest_size=12,
            )
        )

    return functions


def extract_functions(path: Path) -> list[FunctionInfo]:
    """Extract all Dart functions below a directory path."""
    return extract_functions_from_directory(
        path, find_dart_files, extract_dart_functions
    )
