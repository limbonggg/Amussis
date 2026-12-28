"""Quality and maintainability oriented tree-level smell detectors."""

from __future__ import annotations

import ast
from collections.abc import Iterator

from amussis.languages.python._ast_cache import (
    FUNCTION_NODES,
    FUNCTION_OR_LAMBDA_NODES,
    SCOPE_NODES,
)
from amussis.languages.python.detectors.smells_ast._helpers import (
    _is_docstring,
    _is_log_or_print,
    _is_return_none,
    _is_trivial_if,
    _iter_nodes,
)
from amussis.languages.python.detectors.smells_ast._tree_quality_detectors_types import (
    _detect_annotation_quality as _detect_annotation_quality,
)
from amussis.languages.python.detectors.smells_ast._tree_quality_detectors_types import (
    _detect_optional_param_sprawl as _detect_optional_param_sprawl,
)

_TERMINAL_NODES = (ast.Return, ast.Raise, ast.Break, ast.Continue)
_CONDITIONAL_NODES = (
    ast.If,
    ast.For,
    ast.While,
    ast.With,
    ast.Try,
    ast.ExceptHandler,
)
_NOOP_SKIP_NAMES = {
    "__init__",
    "__str__",
    "__repr__",
    "__enter__",
    "__exit__",
    "__del__",
    "__hash__",
    "__eq__",
    "__lt__",
    "__le__",
    "__gt__",
    "__ge__",
    "__ne__",
    "__bool__",
    "__len__",
}
_DISPLAY_HELPER_PREFIXES = ("_print_", "_render_", "_show_")


def _is_unreachable_stmt(stmt: ast.stmt, next_stmt: ast.stmt | None) -> bool:
    if next_stmt is None or not isinstance(stmt, _TERMINAL_NODES):
        return False
    if isinstance(next_stmt, ast.Expr) and isinstance(next_stmt.value, ast.Constant):
        return False
    return True


def _unreachable_entry(filepath: str, stmt: ast.stmt, next_stmt: ast.stmt) -> dict:
    return {
        "file": filepath,
        "line": next_stmt.lineno,
        "content": f"unreachable after {type(stmt).__name__.lower()} on line {stmt.lineno}",
    }


def _attr_statement_blocks(stmt: ast.stmt) -> list[list[ast.stmt]]:
    blocks: list[list[ast.stmt]] = []
    for attr in ("body", "orelse", "finalbody"):
        block = getattr(stmt, attr, None)
        if not isinstance(block, list):
            continue
        child_stmts = [s for s in block if isinstance(s, ast.stmt)]
        if child_stmts:
            blocks.append(child_stmts)
    return blocks


def _handler_statement_blocks(stmt: ast.stmt) -> list[list[ast.stmt]]:
    if isinstance(stmt, (ast.Try, ast.TryStar)):
        return [handler.body for handler in stmt.handlers]
    if isinstance(stmt, ast.Match):
        return [case.body for case in stmt.cases]
    return []


def _collect_unreachable(
    filepath: str, stmts: list[ast.stmt], results: list[dict]
) -> None:
    for i, stmt in enumerate(stmts):
        next_stmt = stmts[i + 1] if i + 1 < len(stmts) else None
        if _is_unreachable_stmt(stmt, next_stmt):
            results.append(_unreachable_entry(filepath, stmt, next_stmt))
        for child_block in _attr_statement_blocks(stmt) + _handler_statement_blocks(stmt):
            _collect_unreachable(filepath, child_block, results)


def _is_name_node(node: ast.AST, name: str) -> bool:
    return isinstance(node, ast.Name) and node.id == name


def _is_constant_value(node: ast.AST, value: object) -> bool:
    return isinstance(node, ast.Constant) and node.value == value


def _iter_function_scope_nodes(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> Iterator[ast.AST]:
    """Iterate nodes in this function body, skipping nested function scopes."""
    stack: list[ast.AST] = list(reversed(node.body))
    while stack:
        current = stack.pop()
        yield current
        if isinstance(current, FUNCTION_OR_LAMBDA_NODES):
            continue
        for child in reversed(list(ast.iter_child_nodes(current))):
            stack.append(child)


def _is_long_enough_function(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    if not hasattr(node, "end_lineno") or not node.end_lineno:
        return False
    loc = node.end_lineno - node.lineno + 1
    return loc >= 4 and not node.decorator_list


def _function_returns_and_conditional(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> tuple[list[ast.Return], bool]:
    returns: list[ast.Return] = []
    has_conditional = False
    for child in _iter_function_scope_nodes(node):
        if isinstance(child, ast.Return):
            returns.append(child)
        if isinstance(child, _CONDITIONAL_NODES):
            has_conditional = True
    return returns, has_conditional


def _constant_return_label(returns: list[ast.Return]) -> str | None:
    values: set[str] = set()
    for ret in returns:
        if ret.value is None:
            values.add(repr(None))
        elif isinstance(ret.value, ast.Constant):
            values.add(repr(ret.value.value))
        else:
            return None
    if len(values) != 1:
        return None
    label = next(iter(values))
    return None if label == "None" else label


def _skip_noop_function(
    node: ast.FunctionDef | ast.AsyncFunctionDef, filepath: str
) -> bool:
    if node.name in _NOOP_SKIP_NAMES:
        return True
    normalized = filepath.replace("\\", "/")
    if "app/commands/" in normalized and node.name.startswith(_DISPLAY_HELPER_PREFIXES):
        return True
    return bool(node.decorator_list)


def _function_body_without_docstring(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
) -> list[ast.stmt]:
    body = node.body
    if body and _is_docstring(body[0]):
        return body[1:]
    return body


def _is_trivial_noop_statement(stmt: ast.stmt) -> bool:
    if isinstance(stmt, ast.Pass):
        return True
    if _is_return_none(stmt):
        return True
    if _is_log_or_print(stmt):
        return True
    return _is_trivial_if(stmt)


def _all_trivial_noop_statements(body: list[ast.stmt]) -> bool:
    for stmt in body:
        if not _is_trivial_noop_statement(stmt):
            return False
    return True


def _parameter_names(node: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    return {
        a.arg for a in node.args.args + node.args.posonlyargs + node.args.kwonlyargs
    }


def _deleted_param_names(stmt: ast.stmt, param_names: set[str]) -> list[str]:
    if not isinstance(stmt, ast.Delete):
        return []
    return [
        target.id
        for target in stmt.targets
        if isinstance(target, ast.Name) and target.id in param_names
    ]


__all__ = [
    "_detect_annotation_quality",
    "_detect_constant_return",
    "_detect_del_param",
    "_detect_noop_function",
    "_detect_optional_param_sprawl",
    "_detect_unreachable_code",
]


def _detect_unreachable_code(
    filepath: str,
    tree: ast.Module,
    all_nodes: tuple[ast.AST, ...] | None = None,
) -> list[dict]:
    """Flag statements after unconditional return/raise/break/continue.

    Walks every statement block (function body, if/else body, etc.) and flags
    any statement that follows an unconditional flow-control statement.
    """
    results: list[dict] = []

    def _check_block(stmts: list[ast.stmt]) -> None:
        _collect_unreachable(filepath, stmts, results)

    for node in _iter_nodes(tree, all_nodes, (ast.FunctionDef, ast.AsyncFunctionDef)):
        _check_block(node.body)
    return results


def _is_main_module_guard(node: ast.AST) -> bool:
    """Return whether a statement is exactly ``if __name__ == "__main__"``."""
    if not isinstance(node, ast.If) or not isinstance(node.test, ast.Compare):
        return False
    test = node.test
    if len(test.ops) != 1 or not isinstance(test.ops[0], ast.Eq):
        return False
    if len(test.comparators) != 1:
        return False
    if not _is_name_node(test.left, "__name__"):
        return False
    return _is_constant_value(test.comparators[0], "__main__")


def _main_guard_invokes_main(guard: ast.If) -> bool:
    """Return whether a module-main guard directly executes ``main()``."""
    stack: list[ast.AST] = list(reversed(guard.body))
    while stack:
        current = stack.pop()
        if isinstance(current, ast.Call) and isinstance(current.func, ast.Name):
            if current.func.id == "main":
                return True
        if isinstance(current, SCOPE_NODES):
            continue
        stack.extend(reversed(list(ast.iter_child_nodes(current))))
    return False


def _find_top_level_cli_main(
    tree: ast.Module,
) -> ast.FunctionDef | ast.AsyncFunctionDef | None:
    """Return the top-level ``main`` invoked by a module-main guard, if any."""
    if not any(
        _is_main_module_guard(statement) and _main_guard_invokes_main(statement)
        for statement in tree.body
    ):
        return None
    for statement in reversed(tree.body):
        if isinstance(statement, FUNCTION_NODES) and statement.name == "main":
            return statement
    return None


def _detect_constant_return(
    filepath: str,
    tree: ast.Module,
    all_nodes: tuple[ast.AST, ...] | None = None,
) -> list[dict]:
    """Flag functions that always return the same constant value.

    Analyzes all return paths — if every return statement returns the same
    literal value (True, False, None, a number, or a string), the function
    likely has dead logic or is a stub masquerading as real code.
    """
    cli_main = _find_top_level_cli_main(tree)
    results: list[dict] = []
    for node in _iter_nodes(tree, all_nodes, (ast.FunctionDef, ast.AsyncFunctionDef)):
        if node is cli_main:
            continue
        if not _is_long_enough_function(node):
            continue

        returns, has_conditional = _function_returns_and_conditional(node)
        if len(returns) < 2 or not has_conditional:
            continue

        val = _constant_return_label(returns)
        if val is None:
            continue
        results.append(
            {
                "file": filepath,
                "line": node.lineno,
                "content": f"{node.name}() always returns {val} ({len(returns)} return sites)",
            }
        )
    return results


def _detect_noop_function(
    filepath: str,
    tree: ast.Module,
    all_nodes: tuple[ast.AST, ...] | None = None,
) -> list[dict]:
    """Flag non-trivial functions whose body does nothing useful.

    A function is noop if its body contains only: pass, return, logging calls,
    and early-return ifs with trivial bodies. Excludes __init__, abstract methods,
    property getters, short functions (< 3 statements), and decorated functions.
    """
    results: list[dict] = []
    for node in _iter_nodes(tree, all_nodes, (ast.FunctionDef, ast.AsyncFunctionDef)):
        if _skip_noop_function(node, filepath):
            continue
        body = _function_body_without_docstring(node)
        if len(body) < 3:
            continue
        if not _all_trivial_noop_statements(body):
            continue
        results.append(
            {
                "file": filepath,
                "line": node.lineno,
                "content": f"{node.name}() — {len(body)} statements, all trivial (pass/return/log)",
            }
        )
    return results


def _detect_del_param(
    filepath: str,
    tree: ast.Module,
    all_nodes: tuple[ast.AST, ...] | None = None,
) -> list[dict]:
    """Flag functions that ``del`` a parameter in the first 3 body statements.

    ``del param`` immediately after receiving it means the parameter shouldn't
    be in the signature at all — the caller shouldn't be passing it.
    """
    results: list[dict] = []
    for node in _iter_nodes(tree, all_nodes, (ast.FunctionDef, ast.AsyncFunctionDef)):
        param_names = _parameter_names(node)
        if not param_names:
            continue
        body = _function_body_without_docstring(node)
        for stmt in body[:3]:
            for target_id in _deleted_param_names(stmt, param_names):
                results.append(
                    {
                        "file": filepath,
                        "line": stmt.lineno,
                        "content": f"del {target_id} — remove from function signature",
                    }
                )
    return results
