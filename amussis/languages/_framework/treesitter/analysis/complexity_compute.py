"""Shared compute-factory preamble for tree-sitter complexity metrics."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from .complexity_shared import ComputeFn

if TYPE_CHECKING:
    from amussis.languages._framework.treesitter import TreeSitterLangSpec

MeasureFn = Callable[[str, dict[str, Any]], tuple[int, str] | None]
EnsureParserFn = Callable[[dict[str, Any], "TreeSitterLangSpec"], None]


def make_file_compute(
    spec: TreeSitterLangSpec,
    measure: MeasureFn,
    *,
    ensure_parser: EnsureParserFn | None = None,
) -> ComputeFn:
    """Return a compute closure that runs *measure* once per non-empty filepath."""
    _cached_parser: dict[str, Any] = {}

    def compute(
        content: str, lines: list[str], *, _filepath: str = ""
    ) -> tuple[int, str] | None:
        del content, lines
        if not _filepath:
            return None
        if ensure_parser is not None:
            ensure_parser(_cached_parser, spec)
        return measure(_filepath, _cached_parser)

    return compute


def parsed_tree(
    filepath: str,
    get_tree: Callable[..., Any],
    parser: Any,
    grammar: str,
) -> Any | None:
    """Return the cached parse tree for *filepath*, or ``None`` when unparsed."""
    cached = get_tree(filepath, parser, grammar)
    if cached is None:
        return None
    _source, tree = cached
    return tree


def max_nested_node_depth(tree: Any, node_types: frozenset[str]) -> int:
    """Return the deepest nesting of nodes whose type is in *node_types*."""
    max_depth = 0
    stack: list[tuple[Any, int]] = [(tree.root_node, 0)]
    while stack:
        node, depth = stack.pop()
        if node.type in node_types:
            depth += 1
            if depth > max_depth:
                max_depth = depth
        children = node.children
        for child in reversed(children):
            stack.append((child, depth))
    return max_depth


__all__ = ["make_file_compute", "max_nested_node_depth", "parsed_tree"]
