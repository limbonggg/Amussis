"""Callback/closure nesting metric for tree-sitter complexity."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..imports.cache import get_or_parse_tree
from .complexity_compute import make_file_compute, max_nested_node_depth, parsed_tree
from .complexity_shared import ComputeFn, _ensure_parser

if TYPE_CHECKING:
    from amussis.languages._framework.treesitter import TreeSitterLangSpec


_CLOSURE_NODE_TYPES = frozenset(
    {
        "arrow_function",
        "function_expression",
        "function",
        "lambda_expression",
        "closure_expression",
        "lambda",
        "anonymous_function",
        "block_argument",
        "func_literal",
        "anonymous_function_creation_expression",
    }
)


def make_callback_depth_compute(spec: TreeSitterLangSpec) -> ComputeFn:
    """Build a complexity compute callback for callback/closure nesting depth."""

    def measure(
        filepath: str, cached_parser: dict[str, Any]
    ) -> tuple[int, str] | None:
        tree = parsed_tree(
            filepath,
            get_or_parse_tree,
            cached_parser["parser"],
            spec.grammar,
        )
        if tree is None:
            return None
        max_depth = max_nested_node_depth(tree, _CLOSURE_NODE_TYPES)
        if max_depth <= 1:
            return None
        return max_depth, f"callback depth {max_depth}"

    return make_file_compute(spec, measure, ensure_parser=_ensure_parser)


__all__ = ["make_callback_depth_compute"]
