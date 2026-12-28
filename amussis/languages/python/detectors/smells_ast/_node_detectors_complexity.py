"""Node detectors for complexity and cached-global smells."""

from __future__ import annotations

import ast

from amussis.languages.python._ast_cache import walk_nodes

_DECISION_TYPES = (
    ast.If, ast.IfExp, ast.For, ast.AsyncFor, ast.While,
    ast.ExceptHandler, ast.With, ast.AsyncWith, ast.Assert,
)


def _compute_cyclomatic_complexity(node: ast.AST) -> int:
    """Compute cyclomatic complexity for a function AST node."""
    complexity = 1
    for child in walk_nodes(node):
        if isinstance(child, _DECISION_TYPES):
            complexity += 1
        elif isinstance(child, ast.BoolOp):
            complexity += len(child.values) - 1
    return complexity


def _detect_high_cyclomatic_complexity(
    filepath: str,
    node: ast.AST,
    tree: ast.Module | None = None,
) -> list[dict]:
    """Flag functions with cyclomatic complexity > 12."""
    del tree
    complexity = _compute_cyclomatic_complexity(node)
    if complexity > 12:
        return [
            {
                "file": filepath,
                "line": node.lineno,
                "content": f"{node.name}() - cyclomatic complexity {complexity}",
            }
        ]
    return []


def _is_cache_decorator(dec: ast.AST) -> bool:
    if isinstance(dec, ast.Name):
        return dec.id in ("lru_cache", "cache")
    if isinstance(dec, ast.Call) and isinstance(dec.func, ast.Name):
        return dec.func.id in ("lru_cache", "cache")
    if isinstance(dec, ast.Attribute):
        return dec.attr in ("lru_cache", "cache")
    return False


def _has_cache_decorator(node: ast.AST) -> bool:
    return any(_is_cache_decorator(dec) for dec in node.decorator_list)


def _cached_parameter_names(node: ast.AST) -> set[str]:
    args = node.args
    names = {arg.arg for arg in args.args + args.posonlyargs + args.kwonlyargs}
    if args.vararg:
        names.add(args.vararg.arg)
    if args.kwarg:
        names.add(args.kwarg.arg)
    return names


def _is_mutable_global_value(value: ast.expr | None) -> bool:
    return isinstance(value, ast.List | ast.Dict | ast.Set | ast.Call)


def _assign_target_names(stmt: ast.Assign) -> set[str]:
    return {
        target.id for target in stmt.targets if isinstance(target, ast.Name)
    }


def _annotated_global_name(stmt: ast.stmt) -> str | None:
    if not isinstance(stmt, ast.AnnAssign):
        return None
    if not isinstance(stmt.target, ast.Name) or not _is_mutable_global_value(stmt.value):
        return None
    return stmt.target.id


def _statement_mutable_names(stmt: ast.stmt) -> set[str]:
    if isinstance(stmt, ast.Assign) and _is_mutable_global_value(stmt.value):
        return _assign_target_names(stmt)
    annotated = _annotated_global_name(stmt)
    return {annotated} if annotated else set()


def _module_mutable_names(tree: ast.Module) -> set[str]:
    names: set[str] = set()
    for stmt in tree.body:
        names.update(_statement_mutable_names(stmt))
    return names


def _first_mutable_global_reference(
    node: ast.AST,
    module_mutables: set[str],
    param_names: set[str],
) -> str | None:
    for child in walk_nodes(node):
        if (
            isinstance(child, ast.Name)
            and child.id in module_mutables
            and child.id not in param_names
        ):
            return child.id
    return None


def _detect_lru_cache_mutable(
    filepath: str,
    node: ast.AST,
    tree: ast.Module,
) -> list[dict]:
    """Flag cached functions that reference mutable module-level variables."""
    if not _has_cache_decorator(node):
        return []

    param_names = _cached_parameter_names(node)
    module_mutables = _module_mutable_names(tree)
    mutable_name = _first_mutable_global_reference(node, module_mutables, param_names)
    if mutable_name is None:
        return []
    return [
        {
            "file": filepath,
            "line": node.lineno,
            "content": f"@lru_cache on {node.name}() reads mutable global '{mutable_name}'",
        }
    ]


__all__ = [
    "_compute_cyclomatic_complexity",
    "_detect_high_cyclomatic_complexity",
    "_detect_lru_cache_mutable",
]
