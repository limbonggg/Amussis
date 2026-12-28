"""Parametrize-row AST helpers for dynamic import spec crediting.

Split out of ``test_coverage.py`` to keep that hook module under its
grandfathered size ceiling. ``_emit_parametrize_dynamic_specs`` stays there
as the entry point and composes these helpers: table resolution, literal row
extraction, and emission of row values passed to dynamic-load calls.
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterator
from typing import TypeGuard

from amussis.languages.python._ast_literals import string_constant as _string_constant

_PATH_TRACE_DEPTH_LIMIT = 8


def _callee_name(func: ast.expr) -> str | None:
    """Called name for an ``ast.Name`` or ``ast.Attribute`` callee, else None."""
    if isinstance(func, ast.Attribute):
        return func.attr
    return getattr(func, "id", None)


def _literal_truth(node: ast.AST) -> bool | None:
    """Return truth for a constant or its direct negation, otherwise None."""
    if isinstance(node, ast.Constant):
        return bool(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        if isinstance(node.operand, ast.Constant):
            return not bool(node.operand.value)
    return None


def _is_proven_dead_in_if(node: ast.AST, parent: ast.If) -> bool:
    truth = _literal_truth(parent.test)
    if truth is False:
        return node in parent.body
    if truth is True:
        return node in parent.orelse
    return False


def _is_proven_dead_branch(
    node: ast.AST, parents: dict[ast.AST, ast.AST]
) -> bool:
    """Whether a literal ``if`` condition makes this AST node unreachable."""
    parent = parents.get(node)
    while parent is not None:
        if isinstance(parent, ast.If) and _is_proven_dead_in_if(node, parent):
            return True
        node = parent
        parent = parents.get(node)
    return False


def _table_rows(
    node: ast.AST | None, assigned: dict[str, list[ast.expr]], depth: int = 0
) -> ast.List | ast.Tuple | None:
    """Resolve a table expression to its list/tuple of rows.

    Follows same-file name bindings and ``+`` concatenations of table
    literals, so ``ROWS = A + B`` decorating a parametrize stays visible.
    Everything beyond that (computed rows) stays blind.
    """
    if depth > _PATH_TRACE_DEPTH_LIMIT:
        return None
    if isinstance(node, (ast.List, ast.Tuple)):
        return node
    if isinstance(node, ast.Name):
        return _sole_table_binding(assigned, node.id, depth + 1)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left = _table_rows(node.left, assigned, depth + 1)
        right = _table_rows(node.right, assigned, depth + 1)
        if left is None:
            return right
        if right is None:
            return left
        return ast.Tuple(elts=list(left.elts) + list(right.elts), ctx=ast.Load())
    return None


def _sole_table_binding(
    assigned: dict[str, list[ast.expr]], name: str, depth: int
) -> ast.List | ast.Tuple | None:
    """The one table every binding of a name resolves to, else None.

    Unanimous-literal semantics for parametrize tables: a name bound
    anywhere to a non-table (or to differing tables) stays blind, so a
    decorator can never credit rows from a binding it did not run with.
    """
    values = assigned.get(name)
    if not values:
        return None
    tables: list[ast.List | ast.Tuple] = []
    for value in values:
        table = _table_rows(value, assigned, depth)
        if table is None:
            return None
        tables.append(table)
    if len({ast.dump(table) for table in tables}) != 1:
        return None
    return tables[0]


def _sole_expr_binding(values: list[ast.expr] | None) -> ast.expr | None:
    """The row value every binding of a name shares, else None.

    Unanimous-literal semantics for parametrize rows: a name rebound to a
    different row (or partly bound to computed values) has no single
    meaning, so the row stays blind instead of crediting a later binding.
    """
    if not values:
        return None
    if len({ast.dump(value) for value in values}) != 1:
        return None
    return values[0]


def _parametrize_decorator(
    deco: ast.expr,
) -> tuple[ast.Call, list[str]] | None:
    """Parametrize call and declared parameter names for one decorator, else None."""
    if not isinstance(deco, ast.Call):
        return None
    if _callee_name(deco.func) != "parametrize" or len(deco.args) < 2:
        return None
    argnames = _string_constant(deco.args[0])
    if not argnames:
        return None
    return deco, [name.strip() for name in argnames.split(",")]


def _resolved_parametrize_rows(
    values: ast.List | ast.Tuple, assigned: dict[str, list[ast.expr]]
) -> Iterator[ast.expr]:
    """Yield table rows with grouped row-name constants resolved."""
    for raw_row in values.elts:
        row = raw_row
        if isinstance(row, ast.Name):
            # Rows may be grouped through same-file constants.
            resolved = _sole_expr_binding(assigned.get(row.id))
            if resolved is None:
                continue
            row = resolved
        yield row


def _single_row_value(row: ast.expr) -> str | None:
    value = _string_constant(row)
    if value is None and isinstance(row, (ast.Tuple, ast.List)) and row.elts:
        value = _string_constant(row.elts[0])
    return value


def _row_spec_values(row: ast.expr, names: list[str]) -> Iterator[tuple[str, str]]:
    """Literal parameter values one parametrize row binds in ``names`` order."""
    if len(names) == 1:
        value = _single_row_value(row)
        if value is not None:
            yield names[0], value
        return
    if isinstance(row, (ast.Tuple, ast.List)):
        for name, elt in zip(names, row.elts):
            value = _string_constant(elt)
            if value is not None:
                yield name, value


def _parametrize_rows_by_name(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    assigned: dict[str, list[ast.expr]],
) -> dict[str, list[str]]:
    """Map each parametrized parameter to its literal row values, in order."""
    rows_by_name: dict[str, list[str]] = {}
    for deco in node.decorator_list:
        parsed = _parametrize_decorator(deco)
        if parsed is None:
            continue
        call, names = parsed
        values = _table_rows(call.args[1], assigned)
        if values is None:
            continue
        for row in _resolved_parametrize_rows(values, assigned):
            for name, value in _row_spec_values(row, names):
                rows_by_name.setdefault(name, []).append(value)
    return rows_by_name


def _is_emittable_dynamic_call(
    call: ast.AST,
    call_names: frozenset[str],
    parents: dict[ast.AST, ast.AST],
) -> TypeGuard[ast.Call]:
    if not isinstance(call, ast.Call):
        return False
    if _is_proven_dead_branch(call, parents):
        return False
    if _callee_name(call.func) not in call_names or not call.args:
        return False
    return True


def _emit_parametrize_call_specs(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    rows_by_name: dict[str, list[str]],
    call_names: frozenset[str],
    emit: Callable[[str | None], None],
    parents: dict[ast.AST, ast.AST],
) -> None:
    """Emit row specs consumed by dynamic-load calls inside one test function."""
    for call in ast.walk(node):
        if not _is_emittable_dynamic_call(call, call_names, parents):
            continue
        arg = call.args[0]
        if isinstance(arg, ast.Name):
            for spec in rows_by_name.get(arg.id, ()):
                emit(spec)
