"""Function-oriented complexity metrics (length, cyclomatic, params)."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from ..imports.cache import get_or_parse_tree
from .complexity_compute import make_file_compute
from .complexity_shared import ComputeFn, _ensure_parser

if TYPE_CHECKING:
    from amussis.languages._framework.treesitter import TreeSitterLangSpec


def _function_matches(
    spec: TreeSitterLangSpec, cached_parser: dict[str, Any], filepath: str
) -> list[tuple[int, dict[str, Any]]] | None:
    """Parse *filepath* once and return the spec's function query matches.

    Shared compute preamble: parser/query cache, tree cache, and the query
    hand-off. ``None`` means the file could not be parsed, which every metric
    reports as "no value" rather than zero.
    """
    from .extractors import _run_query

    _ensure_parser(cached_parser, spec, with_query=True)
    parser = cached_parser["parser"]
    query = cached_parser["query"]
    cached = get_or_parse_tree(filepath, parser, spec.grammar)
    if cached is None:
        return None
    _source, tree = cached
    return _run_query(query, tree.root_node)


def _make_function_aggregate_compute(
    spec: TreeSitterLangSpec,
    metric: Callable[[Any], int],
    *,
    minimum: int,
    label_template: str,
) -> ComputeFn:
    from .extractors import _unwrap_node

    def measure(
        filepath: str, cached_parser: dict[str, Any]
    ) -> tuple[int, str] | None:
        matches = _function_matches(spec, cached_parser, filepath)
        if matches is None:
            return None
        best = 0
        for _pattern_idx, captures in matches:
            func_node = _unwrap_node(captures.get("func"))
            if not func_node:
                continue
            value = metric(func_node)
            if value > best:
                best = value
        if best <= minimum:
            return None
        return best, label_template.format(best)

    return make_file_compute(spec, measure)


def _long_function_loc(func_node) -> int:
    return func_node.end_point[0] - func_node.start_point[0] + 1


def make_long_functions_compute(spec: TreeSitterLangSpec) -> ComputeFn:
    """Build a complexity compute callback for longest function LOC."""
    return _make_function_aggregate_compute(
        spec,
        _long_function_loc,
        minimum=0,
        label_template="longest function {} LOC",
    )


_BRANCHING_NODE_TYPES = frozenset(
    {
        "if_statement",
        "if_expression",
        "if_let_expression",
        "elif_clause",
        "else_if",
        "for_statement",
        "for_expression",
        "for_in_statement",
        "while_statement",
        "while_expression",
        "do_statement",
        "loop_expression",
        "case_clause",
        "match_arm",
        "match_conditional_expression",
        "catch_clause",
        "rescue",
        "except_clause",
        "ternary_expression",
        "conditional_expression",
        "binary_expression",
    }
)

_LOGICAL_OPS = frozenset({"&&", "||", "and", "or"})


def _is_logical_operator_child(child) -> bool:
    if child.type in _LOGICAL_OPS:
        return True
    if child.child_count != 0 or not child.text:
        return False
    child_text = (
        child.text
        if isinstance(child.text, str)
        else child.text.decode("utf-8", "replace")
    )
    return child_text in _LOGICAL_OPS


def _is_decision_node(current) -> bool:
    if current.type not in _BRANCHING_NODE_TYPES:
        return False
    if current.type != "binary_expression":
        return True
    return any(_is_logical_operator_child(child) for child in current.children)


def _count_decisions(node) -> int:
    """Count decision points in a function subtree."""
    count = 0
    stack = [node]
    while stack:
        current = stack.pop()
        if _is_decision_node(current):
            count += 1
        stack.extend(reversed(current.children))
    return count


def _cyclomatic_metric(func_node) -> int:
    return 1 + _count_decisions(func_node)


def make_cyclomatic_complexity_compute(spec: TreeSitterLangSpec) -> ComputeFn:
    """Build a complexity compute callback for max per-function cyclomatic score."""
    return _make_function_aggregate_compute(
        spec,
        _cyclomatic_metric,
        minimum=1,
        label_template="cyclomatic complexity {}",
    )


def make_max_params_compute(spec: TreeSitterLangSpec) -> ComputeFn:
    """Build a complexity compute callback for max parameter count."""
    from .extractors import _extract_param_names

    def _param_count(func_node) -> int:
        params = _extract_param_names(func_node)
        return sum(1 for param in params if param not in ("self", "cls", "this"))

    return _make_function_aggregate_compute(
        spec,
        _param_count,
        minimum=0,
        label_template="{} params",
    )
