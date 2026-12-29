"""Nesting-depth complexity metrics for tree-sitter languages."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..imports.cache import get_or_parse_tree
from .complexity_callbacks import make_callback_depth_compute
from .complexity_compute import make_file_compute, max_nested_node_depth, parsed_tree
from .complexity_shared import ComputeFn, _ensure_parser

if TYPE_CHECKING:
    from amussis.languages._framework.treesitter import TreeSitterLangSpec


_NESTING_NODE_TYPES = frozenset(
    {
        "if_statement",
        "if_expression",
        "if_let_expression",
        "else_clause",
        "elif_clause",
        "for_statement",
        "for_expression",
        "for_in_statement",
        "while_statement",
        "while_expression",
        "do_statement",
        "loop_expression",
        "try_statement",
        "try_expression",
        "catch_clause",
        "rescue",
        "except_clause",
        "switch_statement",
        "switch_expression",
        "match_expression",
        "case_clause",
        "match_arm",
        "with_statement",
        "with_clause",
        "lambda_expression",
        "closure_expression",
    }
)


def compute_nesting_depth_ts(
    filepath: str, spec: TreeSitterLangSpec, parser, language
) -> int | None:
    """Compute max control-flow nesting depth via iterative AST walk."""
    del language
    tree = parsed_tree(filepath, get_or_parse_tree, parser, spec.grammar)
    if tree is None:
        return None
    return max_nested_node_depth(tree, _NESTING_NODE_TYPES)


def make_nesting_depth_compute(spec: TreeSitterLangSpec) -> ComputeFn:
    """Build a complexity compute callback for max nesting depth."""

    def measure(
        filepath: str, cached_parser: dict[str, Any]
    ) -> tuple[int, str] | None:
        depth = compute_nesting_depth_ts(
            filepath,
            spec,
            cached_parser["parser"],
            cached_parser["language"],
        )
        if depth is None or depth <= 0:
            return None
        return depth, f"nesting depth {depth}"

    return make_file_compute(spec, measure, ensure_parser=_ensure_parser)


__all__ = ["compute_nesting_depth_ts", "make_callback_depth_compute", "make_nesting_depth_compute"]
