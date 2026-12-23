"""Enum bypass and type-strategy census scanners."""

from __future__ import annotations

import ast

from .patterns_core import (
    _EQUALITY_OPS,
    _GENERIC_INT_VALUES,
    _census_type_strategies,
    _collect_enum_defs,
)


def _find_enum_bypass(
    parsed_trees: dict[str, ast.Module],
    enum_defs: dict[tuple[str, str], dict],
) -> list[dict]:
    """Find raw string/int comparisons that match enum member values."""
    if not enum_defs:
        return []
    from .derivations import (
        _collect_tree_summaries,
        _enum_bypass_patterns,
    )

    col = _collect_tree_summaries(parsed_trees)
    col.enum_defs = dict(enum_defs)
    return _enum_bypass_patterns(col)


__all__ = [
    "_EQUALITY_OPS",
    "_GENERIC_INT_VALUES",
    "_census_type_strategies",
    "_collect_enum_defs",
    "_find_enum_bypass",
]
