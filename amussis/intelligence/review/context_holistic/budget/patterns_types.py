"""TypedDict and dict[Any] usage scanners."""

from __future__ import annotations

import ast

from .patterns_core import (
    _VIOLATION_METHODS,
    _annotation_name,
    _collect_typed_dict_defs,
    _first_string_arg,
    _guess_alternative,
    _is_dict_str_any,
)


def _find_typed_dict_usage_violations(
    parsed_trees: dict[str, ast.Module],
    typed_dicts: dict[str, set[str]],
) -> list[dict]:
    """Find .get/.setdefault/.pop calls on TypedDict-annotated variables."""
    if not typed_dicts:
        return []
    from .derivations import (
        _collect_tree_summaries,
        _typed_dict_usage_violations,
    )

    col = _collect_tree_summaries(parsed_trees)
    col.typed_dict_defs = dict(typed_dicts)
    return _typed_dict_usage_violations(col)


def _find_dict_any_annotations(
    parsed_trees: dict[str, ast.Module],
    typed_dict_names: set[str],
) -> list[dict]:
    """Find parameters/returns annotated as dict[str, Any]."""
    from .derivations import (
        _collect_tree_summaries,
        _dict_any_annotations,
    )

    return _dict_any_annotations(
        _collect_tree_summaries(parsed_trees), typed_dict_names
    )


__all__ = [
    "_VIOLATION_METHODS",
    "_annotation_name",
    "_collect_typed_dict_defs",
    "_find_dict_any_annotations",
    "_find_typed_dict_usage_violations",
    "_first_string_arg",
    "_guess_alternative",
    "_is_dict_str_any",
]
