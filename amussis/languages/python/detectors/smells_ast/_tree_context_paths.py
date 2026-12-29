"""Tree-level smell detector for hardcoded path separator usage."""

from __future__ import annotations

import ast

from amussis.languages.python.detectors.smells_ast._helpers import (
    _iter_nodes,
    _looks_like_path_var,
)


def _path_like_name(obj: ast.AST) -> str:
    """Extract a variable-like name from Name/Attribute nodes."""
    if isinstance(obj, ast.Name):
        return obj.id
    if isinstance(obj, ast.Attribute):
        return obj.attr
    return ""


def _split_slash_target(node: ast.Call) -> ast.expr | None:
    if not isinstance(node.func, ast.Attribute):
        return None
    if node.func.attr != "split" or len(node.args) != 1:
        return None
    arg = node.args[0]
    if not isinstance(arg, ast.Constant) or arg.value != "/":
        return None
    return node.func.value


def _relpath_func(obj: ast.AST) -> ast.Attribute | None:
    if not isinstance(obj, ast.Call) or not isinstance(obj.func, ast.Attribute):
        return None
    if obj.func.attr not in ("relpath", "relative_to"):
        return None
    return obj.func


def _match_split_slash(filepath: str, node: ast.Call) -> dict | None:
    """Match ``path_var.split('/')`` style hardcoded separator usage."""
    obj = _split_slash_target(node)
    if obj is None:
        return None

    relpath_func = _relpath_func(obj)
    if relpath_func is not None:
        return {
            "file": filepath,
            "line": node.lineno,
            "content": f'{ast.dump(relpath_func)[:40]}.split("/")',
        }

    var_name = _path_like_name(obj)
    if var_name and _looks_like_path_var(var_name):
        return {
            "file": filepath,
            "line": node.lineno,
            "content": f'{var_name}.split("/")',
        }
    return None


def _startswith_literal_call(node: ast.Call) -> tuple[str, ast.expr] | None:
    if not isinstance(node.func, ast.Attribute) or node.func.attr != "startswith":
        return None
    if len(node.args) != 1:
        return None
    arg = node.args[0]
    if not isinstance(arg, ast.Constant) or not isinstance(arg.value, str):
        return None
    return arg.value, node.func.value


def _is_path_startswith_literal(value: str) -> bool:
    return "/" in value and not value.startswith(("@", "http", "//"))


def _match_startswith_slash(filepath: str, node: ast.Call) -> dict | None:
    """Match ``path_var.startswith('x/y')`` patterns with hardcoded slashes."""
    match = _startswith_literal_call(node)
    if match is None:
        return None
    value, obj = match
    if not _is_path_startswith_literal(value):
        return None

    var_name = _path_like_name(obj)
    if var_name and _looks_like_path_var(var_name):
        return {
            "file": filepath,
            "line": node.lineno,
            "content": f'{var_name}.startswith("{value}")',
        }
    return None


def _detect_hardcoded_path_sep(
    filepath: str,
    tree: ast.Module,
    all_nodes: tuple[ast.AST, ...] | None = None,
) -> list[dict]:
    """Flag path-string checks that hardcode '/' separators."""
    results: list[dict] = []
    for node in _iter_nodes(tree, all_nodes, ast.Call):
        split_match = _match_split_slash(filepath, node)
        if split_match is not None:
            results.append(split_match)

        startswith_match = _match_startswith_slash(filepath, node)
        if startswith_match is not None:
            results.append(startswith_match)
    return results


__all__ = ["_detect_hardcoded_path_sep"]
