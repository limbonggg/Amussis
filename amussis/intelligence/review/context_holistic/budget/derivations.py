"""Compact per-file derivations for the abstraction-economy scan.

The scan parses each file once.  Instead of retaining the resulting
``ast.Module`` objects until the post-scan passes finish, it reduces each tree
to the small records those passes actually read.  This module owns the
collector carrying that state, the reduction, and the replays that turn the
records back into the derived report entries.
"""

from __future__ import annotations

import ast
import dataclasses
from collections import defaultdict
from typing import Any

from amussis.base.discovery.file_paths import rel_to_project

from .patterns_core import (
    _EQUALITY_OPS,
    _GENERIC_INT_VALUES,
    _VIOLATION_METHODS,
    _annotation_name,
    _census_type_strategies,
    _collect_enum_defs,
    _first_string_arg,
    _guess_alternative,
    _is_dict_str_any,
)


@dataclasses.dataclass
class _FileDerivations:
    """Compact per-file records replayed by the post-scan passes.

    A parsed file is reduced to these records as soon as it is scanned and the
    tree is then dropped, so the collector never holds a repository's worth of
    ``ast.Module`` objects at once.
    """

    rpath: str
    typed_annotations: list[tuple[str, str]] = dataclasses.field(default_factory=list)
    typed_calls: list[tuple[str, str, str | None, int]] = dataclasses.field(
        default_factory=list
    )
    dict_any_annotations: list[tuple[str, str, int, bool]] = dataclasses.field(
        default_factory=list
    )
    enum_compares: list[tuple[tuple[object, ...], int]] = dataclasses.field(
        default_factory=list
    )


@dataclasses.dataclass
class _AbstractionsCollector:
    """Accumulated state for the abstractions scan pass."""

    util_files: list = dataclasses.field(default_factory=list)
    wrappers_by_file: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    interface_declarations: dict[str, set[str]] = dataclasses.field(
        default_factory=lambda: defaultdict(set)
    )
    implementations: dict[str, set[str]] = dataclasses.field(
        default_factory=lambda: defaultdict(set)
    )
    indirection_hotspots: list[dict[str, Any]] = dataclasses.field(
        default_factory=list
    )
    wide_param_bags: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    delegation_classes: list[dict] = dataclasses.field(default_factory=list)
    facade_modules: list[dict] = dataclasses.field(default_factory=list)
    typed_dict_defs: dict[str, set[str]] = dataclasses.field(default_factory=dict)
    type_shape_clusters: list[dict] = dataclasses.field(default_factory=list)
    file_derivations: dict[str, _FileDerivations] = dataclasses.field(
        default_factory=dict
    )
    enum_defs: dict[tuple[str, str], dict] = dataclasses.field(default_factory=dict)
    type_strategy_census: dict[str, list[dict]] = dataclasses.field(
        default_factory=lambda: {
            "TypedDict": [],
            "dataclass": [],
            "frozen_dataclass": [],
            "NamedTuple": [],
        }
    )
    total_function_signatures: int = 0
    total_wrappers: int = 0


def _reduce_tree(rpath: str, tree: ast.Module) -> _FileDerivations:
    """Reduce one parsed tree to the compact records later passes replay."""
    summary = _FileDerivations(rpath=rpath)
    for node in ast.walk(tree):
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            ann_name = _annotation_name(node.annotation)
            if ann_name is not None:
                summary.typed_annotations.append((node.target.id, ann_name))
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for arg in node.args.posonlyargs + node.args.args + node.args.kwonlyargs:
                if arg.annotation is None:
                    continue
                ann_name = _annotation_name(arg.annotation)
                if ann_name is not None:
                    summary.typed_annotations.append((arg.arg, ann_name))
            all_args = node.args.posonlyargs + node.args.args + node.args.kwonlyargs
            if node.args.vararg:
                all_args.append(node.args.vararg)
            if node.args.kwarg:
                all_args.append(node.args.kwarg)
            for arg in all_args:
                if arg.annotation and _is_dict_str_any(arg.annotation):
                    summary.dict_any_annotations.append(
                        (node.name, arg.arg, arg.lineno, False)
                    )
            if node.returns and _is_dict_str_any(node.returns):
                summary.dict_any_annotations.append(
                    (node.name, "(return)", node.lineno, True)
                )
        elif isinstance(node, ast.Call):
            func = node.func
            if (
                isinstance(func, ast.Attribute)
                and func.attr in _VIOLATION_METHODS
                and isinstance(func.value, ast.Name)
            ):
                summary.typed_calls.append(
                    (func.value.id, func.attr, _first_string_arg(node), node.lineno)
                )
        elif isinstance(node, ast.Compare):
            if not all(isinstance(op, _EQUALITY_OPS) for op in node.ops):
                continue
            values = tuple(
                item.value
                for item in (node.left, *node.comparators)
                if isinstance(item, ast.Constant)
            )
            if values:
                summary.enum_compares.append((values, node.lineno))
    return summary


def _collect_tree_summaries(
    parsed_trees: dict[str, ast.Module],
) -> _AbstractionsCollector:
    """Build a collector of compact records from parsed trees.

    Legacy AST entry points delegate to the replay passes through this helper
    so the rule implementations live in one place. This populates only
    ``file_derivations``; census and enum maps stay empty and must be filled
    by the caller or use ``_collect_tree_derivations``.
    """
    col = _AbstractionsCollector()
    for filepath, tree in parsed_trees.items():
        col.file_derivations[filepath] = _reduce_tree(rel_to_project(filepath), tree)
    return col


def _collect_tree_derivations(
    col: _AbstractionsCollector,
    filepath: str,
    rpath: str,
    tree: ast.Module,
) -> None:
    """Reduce one parsed file to the compact records later passes replay.

    Only names, line numbers and literal values are kept; the tree is released
    when the caller returns, so retained memory tracks corpus metadata instead
    of corpus AST size.
    """
    col.file_derivations[filepath] = _reduce_tree(rpath, tree)
    for strategy, items in _census_type_strategies({rpath: tree}).items():
        col.type_strategy_census[strategy].extend(items)
    col.enum_defs.update(_collect_enum_defs({rpath: tree}))


def _typed_dict_usage_violations(col: _AbstractionsCollector) -> list[dict]:
    """Replay retained annotation/call records against the final TypedDict set."""
    if not col.typed_dict_defs:
        return []

    violations: list[dict] = []
    for summary in col.file_derivations.values():
        typed_vars: dict[str, str] = {}
        for var, ann_name in summary.typed_annotations:
            if ann_name in col.typed_dict_defs:
                typed_vars[var] = ann_name
        if not typed_vars:
            continue

        groups: dict[tuple[str, str, str | None], list[int]] = {}
        for var, method, field, lineno in summary.typed_calls:
            td_name = typed_vars.get(var)
            if td_name is None:
                continue
            groups.setdefault((td_name, method, field), []).append(lineno)

        for (td_name, method, field), lines in groups.items():
            entry: dict[str, object] = {
                "file": summary.rpath,
                "typed_dict_name": td_name,
                "violation_type": method,
                "line": lines[0],
                "count": len(lines),
            }
            if field is not None:
                entry["field"] = field
            violations.append(entry)
    return violations


def _dict_any_annotations(
    col: _AbstractionsCollector, typed_dict_names: set[str]
) -> list[dict]:
    """Replay retained ``dict[str, Any]`` annotation records."""
    results: list[dict] = []
    for summary in col.file_derivations.values():
        for function, param, line, is_return in summary.dict_any_annotations:
            results.append(
                {
                    "file": summary.rpath,
                    "function": function,
                    "param": param,
                    "line": line,
                    "known_alternative": (
                        None
                        if is_return
                        else _guess_alternative(param, typed_dict_names)
                    ),
                }
            )
    return results


def _enum_bypass_patterns(col: _AbstractionsCollector) -> list[dict]:
    """Replay retained comparison records against the collected enum values."""
    if not col.enum_defs:
        return []

    enum_def_files: set[str] = {info["file"] for info in col.enum_defs.values()}
    value_to_enums: dict[object, list[tuple[str, str]]] = {}
    for (_file, enum_name), info in col.enum_defs.items():
        for member_name, value in info["members"].items():
            if isinstance(value, str):
                value_to_enums.setdefault(value, []).append((enum_name, member_name))
            elif isinstance(value, int) and value not in _GENERIC_INT_VALUES:
                value_to_enums.setdefault(value, []).append((enum_name, member_name))
    if not value_to_enums:
        return []

    results: list[dict] = []
    for summary in col.file_derivations.values():
        if summary.rpath in enum_def_files:
            continue
        for values, lineno in summary.enum_compares:
            for key in values:
                if key not in value_to_enums:
                    continue
                for enum_name, member in value_to_enums[key]:
                    results.append(
                        {
                            "file": summary.rpath,
                            "line": lineno,
                            "enum_name": enum_name,
                            "member": member,
                            "raw_value": repr(key),
                        }
                    )
    return results


__all__ = [
    "_AbstractionsCollector",
    "_collect_tree_derivations",
    "_collect_tree_summaries",
    "_dict_any_annotations",
    "_enum_bypass_patterns",
    "_typed_dict_usage_violations",
]
