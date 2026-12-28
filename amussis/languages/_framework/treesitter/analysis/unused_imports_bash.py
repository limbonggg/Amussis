"""Bash sourced-file symbol extraction for unused-import detection.

Resolves a ``source`` target relative to the sourcing script and lists the
function/variable names it defines. Split from ``unused_imports``; the
generic detection path stays in the facade module.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from amussis.base.discovery.file_paths import get_project_root, resolve_path

from ..imports.cache import get_or_parse_tree
from .query_helpers import (
    _make_query,
    _node_text,
    _run_query,
    _unwrap_node,
)

if TYPE_CHECKING:
    from ..types import TreeSitterLangSpec

_BASH_DEFINITION_QUERY = """
    (function_definition
        name: (word) @name)
    (program
        (variable_assignment
            name: (variable_name) @name))
    (program
        (declaration_command
            (variable_assignment
                name: (variable_name) @name)))
"""


def _resolve_sourced_path(
    raw_path: str,
    filepath: str,
    spec: TreeSitterLangSpec,
    scan_path: str | os.PathLike[str] | None,
) -> str | None:
    resolver = spec.resolve_import
    if resolver is None:
        return None
    source_path = resolve_path(filepath)
    try:
        resolved = resolver(
            raw_path, source_path, str(scan_path or get_project_root())
        )
    except (OSError, ValueError):
        return None
    if not resolved:
        return None
    return resolve_path(resolved)


def _extract_defined_names(tree_root, language) -> frozenset[str]:
    definition_query = _make_query(language, _BASH_DEFINITION_QUERY)
    names: set[str] = set()
    for _pattern_idx, captures in _run_query(definition_query, tree_root):
        name_node = _unwrap_node(captures.get("name"))
        if name_node is None:
            continue
        text = _node_text(name_node)
        if text:
            names.add(text)
    return frozenset(names)


def _bash_sourced_symbols(
    raw_path: str,
    filepath: str,
    spec: TreeSitterLangSpec,
    parser,
    language,
    cache: dict[str, frozenset[str]],
    *,
    scan_path: str | os.PathLike[str] | None = None,
) -> frozenset[str]:
    """Extract the function/variable names a sourced Bash file defines.

    Resolves ``raw_path`` relative to the sourcing script. Returns an empty
    set when the sourced file cannot be resolved (variable-based paths,
    missing files) so the caller falls back to the basename heuristic.
    """
    resolved = _resolve_sourced_path(raw_path, filepath, spec, scan_path)
    if resolved is None:
        return frozenset()
    cached_symbols = cache.get(resolved)
    if cached_symbols is not None:
        return cached_symbols

    symbols: frozenset[str] = frozenset()
    parsed = get_or_parse_tree(resolved, parser, spec.grammar)
    if parsed is not None:
        _source, tree = parsed
        symbols = _extract_defined_names(tree.root_node, language)

    cache[resolved] = symbols
    return symbols
