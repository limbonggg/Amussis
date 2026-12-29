"""Runtime-flow safety detectors split from tree_safety_detectors."""

from __future__ import annotations

import ast
from pathlib import Path

from amussis.languages.python.detectors.smells_ast._helpers import _iter_nodes

_CLI_FILENAMES = {"cli.py", "__main__.py", "manage.py", "setup.py"}
_CLI_DIR_PATTERNS = {"/commands/", "/management/"}
_PASS_OR_CONTINUE_NODES: tuple[type[ast.AST], ...] = (ast.Pass, ast.Continue)


def _is_main_guard(test: ast.AST) -> bool:
    """Return True when test is `if __name__ == "__main__"`."""
    if not isinstance(test, ast.Compare):
        return False
    if len(test.ops) != 1 or not isinstance(test.ops[0], ast.Eq):
        return False
    if len(test.comparators) != 1:
        return False

    left, right = test.left, test.comparators[0]

    def _is_name_main(node: ast.AST) -> bool:
        return isinstance(node, ast.Name) and node.id == "__name__"

    def _is_main_literal(node: ast.AST) -> bool:
        return isinstance(node, ast.Constant) and node.value == "__main__"

    return (_is_name_main(left) and _is_main_literal(right)) or (
        _is_name_main(right) and _is_main_literal(left)
    )


def _iter_import_time_calls(tree: ast.Module):
    """Yield calls executed at module import time (excluding __main__ guard)."""
    stack: list[ast.AST] = []
    for stmt in tree.body:
        if isinstance(stmt, ast.If) and _is_main_guard(stmt.test):
            continue
        stack.append(stmt)

    while stack:
        node = stack.pop()
        if isinstance(
            node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef | ast.Lambda
        ):
            continue
        if isinstance(node, ast.Call):
            yield node
        stack.extend(ast.iter_child_nodes(node))


def _call_name(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _is_sys_path_mutation(node: ast.Call) -> bool:
    func = node.func
    if not isinstance(func, ast.Attribute) or func.attr not in {"insert", "append"}:
        return False
    value = func.value
    return (
        isinstance(value, ast.Attribute)
        and value.attr == "path"
        and isinstance(value.value, ast.Name)
        and value.value.id == "sys"
    )


def _detect_import_time_boundary_mutations(
    filepath: str,
    tree: ast.Module,
    all_nodes: tuple[ast.AST, ...] | None = None,
    *,
    smell_id: str,
) -> list[dict]:
    """Flag import-time runtime mutations in non-entrypoint modules."""
    del all_nodes

    results: list[dict] = []
    for call in _iter_import_time_calls(tree):
        if _is_sys_path_mutation(call):
            if smell_id == "import_path_mutation":
                results.append(
                    {
                        "file": filepath,
                        "line": call.lineno,
                        "content": "sys.path mutation at import time",
                    }
                )
            continue

        call_name = _call_name(call)
        if call_name == "load_dotenv":
            if smell_id == "import_env_mutation":
                results.append(
                    {
                        "file": filepath,
                        "line": call.lineno,
                        "content": "load_dotenv() at import time",
                    }
                )
            continue

        if call_name in {"setup_logging", "basicConfig", "dictConfig", "fileConfig"}:
            if smell_id == "import_runtime_init":
                results.append(
                    {
                        "file": filepath,
                        "line": call.lineno,
                        "content": f"{call_name}() at import time",
                    }
                )
    return results


def _sys_exit_content(func: ast.expr) -> str | None:
    if (
        isinstance(func, ast.Attribute)
        and func.attr == "exit"
        and isinstance(func.value, ast.Name)
        and func.value.id == "sys"
    ):
        return "sys.exit() in library code — raise an exception instead"
    if isinstance(func, ast.Name) and func.id in ("exit", "quit"):
        return f"{func.id}() in library code — raise an exception instead"
    return None


def _detect_sys_exit_in_library(
    filepath: str,
    tree: ast.Module,
    all_nodes: tuple[ast.AST, ...] | None = None,
) -> list[dict]:
    """Flag sys.exit()/exit()/quit() outside CLI entry points."""
    basename = Path(filepath).name
    if basename in _CLI_FILENAMES:
        return []
    if any(pattern in filepath for pattern in _CLI_DIR_PATTERNS):
        return []

    results: list[dict] = []
    for node in _iter_nodes(tree, all_nodes, ast.Call):
        content = _sys_exit_content(node.func)
        if content is None:
            continue
        results.append({"file": filepath, "line": node.lineno, "content": content})
    return results


def _is_silent_except_body(body: list[ast.stmt]) -> bool:
    if not body:
        return False
    return all(isinstance(stmt, _PASS_OR_CONTINUE_NODES) for stmt in body)


def _except_clause_label(node: ast.ExceptHandler) -> str:
    if node.type is None:
        return "except:"
    if isinstance(node.type, ast.Name):
        return f"except {node.type.id}:"
    if isinstance(node.type, ast.Tuple):
        names = [
            elt.id if isinstance(elt, ast.Name) else "..."
            for elt in node.type.elts
        ]
        return f"except ({', '.join(names)}):"
    return "except ...:"


def _detect_silent_except(
    filepath: str,
    tree: ast.Module,
    all_nodes: tuple[ast.AST, ...] | None = None,
) -> list[dict]:
    """Flag except handlers that only pass/continue and swallow errors silently."""
    results: list[dict] = []
    for node in _iter_nodes(tree, all_nodes, ast.ExceptHandler):
        body = node.body
        if not _is_silent_except_body(body):
            continue
        clause = _except_clause_label(node)
        body_text = "pass" if isinstance(body[0], ast.Pass) else "continue"
        results.append(
            {
                "file": filepath,
                "line": node.lineno,
                "content": f"{clause} {body_text} — error silently suppressed",
            }
        )
    return results


__all__ = [
    "_detect_import_time_boundary_mutations",
    "_detect_silent_except",
    "_detect_sys_exit_in_library",
]
