"""Node detectors for basic function/class AST smells."""

from __future__ import annotations

import ast

from amussis.languages.python._ast_cache import IMPORT_NODES, walk_nodes
from amussis.languages.python._zones import is_in_tests_dir

from amussis.languages.python.detectors.smells_ast._helpers import (
    _is_docstring,
    _is_return_none,
)


def _is_explicit_return_none(stmt: ast.AST) -> bool:
    """Return whether a statement explicitly returns the ``None`` literal."""
    return (
        isinstance(stmt, ast.Return)
        and isinstance(stmt.value, ast.Constant)
        and stmt.value.value is None
    )


def _detect_monster_functions(
    filepath: str,
    node: ast.AST,
    tree: ast.Module | None = None,
) -> list[dict]:
    """Flag functions longer than 150 LOC."""
    del tree
    if not (hasattr(node, "end_lineno") and node.end_lineno):
        return []
    loc = node.end_lineno - node.lineno + 1
    if loc > 150:
        return [
            {
                "file": filepath,
                "line": node.lineno,
                "content": f"{node.name}() - {loc} LOC",
            }
        ]
    return []


def _single_statement_dead_finding(
    filepath: str,
    node: ast.AST,
    stmt: ast.AST,
    providers: frozenset[tuple[str, str]],
) -> list[dict]:
    if not isinstance(stmt, ast.Pass) and not _is_return_none(stmt):
        return []
    if _is_explicit_return_none(stmt) and (
        filepath,
        node.name,
    ) in providers:
        return []
    return [
        {
            "file": filepath,
            "line": node.lineno,
            "content": f"{node.name}() - body is only {ast.dump(stmt)[:40]}",
        }
    ]


def _two_statement_dead_finding(
    filepath: str,
    node: ast.AST,
    body: list[ast.stmt],
    providers: frozenset[tuple[str, str]],
) -> list[dict]:
    first, second = body
    if not _is_docstring(first):
        return []
    if isinstance(second, ast.Pass):
        desc = "docstring + pass"
    elif _is_return_none(second):
        if _is_explicit_return_none(second) and (
            filepath,
            node.name,
        ) in providers:
            return []
        desc = "docstring + return None"
    else:
        return []
    return [
        {
            "file": filepath,
            "line": node.lineno,
            "content": f"{node.name}() - {desc}",
        }
    ]


def _detect_dead_functions(
    filepath: str,
    node: ast.AST,
    tree: ast.Module | None = None,
    *,
    return_none_callable_default_providers: frozenset[tuple[str, str]] = frozenset(),
) -> list[dict]:
    """Flag functions whose body is only pass, return, or return None.

    A provider that is explicitly used as a typed dataclass callable default is
    allowed to fail closed with ``return None``.  The exemption is intentionally
    limited to the exact provider pairs prepared by the project-level scanner;
    ``pass`` implementations remain dead-function findings.
    """
    del tree
    if node.decorator_list:
        return []
    body = node.body
    if len(body) == 1:
        return _single_statement_dead_finding(
            filepath,
            node,
            body[0],
            return_none_callable_default_providers,
        )
    if len(body) == 2:
        return _two_statement_dead_finding(
            filepath,
            node,
            body,
            return_none_callable_default_providers,
        )
    return []


def _first_deferred_import(
    node: ast.AST, skip_modules: tuple[str, ...]
) -> tuple[ast.Import | ast.ImportFrom, str] | None:
    for child in walk_nodes(node):
        if not isinstance(child, IMPORT_NODES):
            continue
        if child.lineno <= node.lineno:
            continue
        module = getattr(child, "module", None) or ""
        if module in skip_modules:
            continue
        return child, module
    return None


def _deferred_import_names(child: ast.Import | ast.ImportFrom) -> str:
    names = ", ".join(a.name for a in child.names[:3])
    if len(child.names) > 3:
        names += f", +{len(child.names) - 3}"
    return names


def _detect_deferred_imports(
    filepath: str,
    node: ast.AST,
    tree: ast.Module | None = None,
) -> list[dict]:
    """Flag function-level imports (possible circular import workarounds)."""
    del tree
    if is_in_tests_dir(filepath):
        return []
    found = _first_deferred_import(
        node, ("typing", "typing_extensions", "__future__")
    )
    if found is None:
        return []
    child, module = found
    names = _deferred_import_names(child)
    return [
        {
            "file": filepath,
            "line": child.lineno,
            "content": f"import {module or names} inside {node.name}()",
        }
    ]


def _detect_inline_classes(
    filepath: str,
    node: ast.AST,
    tree: ast.Module | None = None,
) -> list[dict]:
    """Flag classes defined inside functions."""
    del tree
    results: list[dict] = []
    for child in node.body:
        if isinstance(child, ast.ClassDef):
            results.append(
                {
                    "file": filepath,
                    "line": child.lineno,
                    "content": f"class {child.name} defined inside {node.name}()",
                }
            )
    return results


__all__ = [
    "_detect_dead_functions",
    "_detect_deferred_imports",
    "_detect_inline_classes",
    "_detect_monster_functions",
]
