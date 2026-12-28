"""Responsibility cohesion detection via tree-sitter function extraction.

Identifies files with multiple disconnected clusters of functions —
a sign of mixed responsibilities ("dumping ground" modules).

Algorithm:
1. Extract all top-level functions in each file
2. Build an intra-file call graph (function A references function B's name)
3. Find connected components via union-find
4. Flag files with 5+ disconnected clusters
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from typing import TYPE_CHECKING, Any

from ..imports.cache import get_or_parse_tree
from .extractors import (
    _get_parser,
    _make_query,
    _node_text,
    _require_parser,
    _run_query,
    _unwrap_node,
)

if TYPE_CHECKING:
    from amussis.languages._framework.treesitter import TreeSitterLangSpec

logger = logging.getLogger(__name__)

_MIN_FUNCTIONS = 8
_MIN_CLUSTERS = 5
_MIN_NON_SINGLETON_CLUSTERS = 3


def _extract_function_bodies(
    source: bytes, query: Any, root_node: Any
) -> dict[str, str]:
    functions: dict[str, str] = {}
    for _pattern_idx, captures in _run_query(query, root_node):
        func_node = _unwrap_node(captures.get("func"))
        name_node = _unwrap_node(captures.get("name"))
        if not func_node or not name_node:
            continue
        name = _node_text(name_node)
        body_bytes = source[func_node.start_byte:func_node.end_byte]
        functions[name] = body_bytes.decode("utf-8", errors="replace")
    return functions


def _function_adjacency(
    functions: dict[str, str], func_names: set[str]
) -> dict[str, set[str]]:
    adjacency: dict[str, set[str]] = defaultdict(set)
    for fn_name, body in functions.items():
        for other_name in func_names:
            if other_name == fn_name:
                continue
            if re.search(r'\b' + re.escape(other_name) + r'\b', body):
                adjacency[fn_name].add(other_name)
                adjacency[other_name].add(fn_name)
    return adjacency


def _enqueue_unvisited(
    queue: list[str], neighbors: set[str], visited: set[str]
) -> None:
    for neighbor in neighbors:
        if neighbor not in visited:
            queue.append(neighbor)


def _connected_components(
    func_names: set[str], adjacency: dict[str, set[str]]
) -> list[list[str]]:
    visited: set[str] = set()
    components: list[list[str]] = []
    for fn_name in func_names:
        if fn_name in visited:
            continue
        component: list[str] = []
        queue = [fn_name]
        while queue:
            current = queue.pop(0)
            if current in visited:
                continue
            visited.add(current)
            component.append(current)
            _enqueue_unvisited(
                queue, adjacency.get(current, set()), visited
            )
        components.append(component)
    return components


def _has_enough_clusters(components: list[list[str]]) -> bool:
    if len(components) < _MIN_CLUSTERS:
        return False
    non_singleton_count = sum(1 for c in components if len(c) > 1)
    return non_singleton_count >= _MIN_NON_SINGLETON_CLUSTERS


def _cohesion_entry(
    filepath: str,
    loc: int,
    functions: dict[str, str],
    components: list[list[str]],
) -> dict:
    components.sort(key=len, reverse=True)
    families = [c[0] for c in components[:8]]
    return {
        "file": filepath,
        "loc": loc,
        "function_count": len(functions),
        "component_count": len(components),
        "component_sizes": [len(c) for c in components],
        "families": families,
    }


def detect_responsibility_cohesion(
    file_list: list[str],
    spec: TreeSitterLangSpec,
    *,
    min_loc: int = 200,
) -> tuple[list[dict], int]:
    """Find files with disconnected function clusters.

    Returns (entries, total_files_checked).
    Each entry: {file, loc, function_count, component_count, families}.

    Raises :class:`GrammarUnavailable` when the grammar cannot be initialised:
    ``([], 0)`` would read as "no low-cohesion files" for files never parsed.
    """
    parser, language = _require_parser(spec.grammar, _get_parser)

    query = _make_query(language, spec.function_query)
    entries: list[dict] = []
    checked = 0

    for filepath in file_list:
        cached = get_or_parse_tree(filepath, parser, spec.grammar)
        if cached is None:
            continue
        source, tree = cached
        checked += 1

        loc = source.count(b"\n") + 1
        if loc < min_loc:
            continue

        functions = _extract_function_bodies(source, query, tree.root_node)
        if len(functions) < _MIN_FUNCTIONS:
            continue

        func_names = set(functions.keys())
        adjacency = _function_adjacency(functions, func_names)
        components = _connected_components(func_names, adjacency)
        if not _has_enough_clusters(components):
            continue

        entries.append(_cohesion_entry(filepath, loc, functions, components))

    entries.sort(key=lambda e: -e["component_count"])
    return entries, checked


__all__ = ["detect_responsibility_cohesion"]
