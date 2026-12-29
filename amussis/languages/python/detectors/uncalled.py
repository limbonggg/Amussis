"""Uncalled private function detection for Python.

Finds underscore-prefixed top-level functions with zero references
across the entire codebase. Only flags high-confidence cases:
- _private (underscore prefix = explicitly internal)
- Top-level only (no method-resolution ambiguity)
- Non-dunder, non-decorated, non-test
- Body > 3 lines (skip trivial helpers)
"""

from __future__ import annotations

import ast
from pathlib import Path

from amussis.base.discovery.file_paths import rel_to_project

from amussis.base.discovery.source import read_file_text
from amussis.languages.python._ast_cache import (
    FUNCTION_NODES,
    IMPORT_NODES,
    parse_python_ast,
    walk_nodes,
)
from amussis.languages.python._zones import is_test_file

_ENTRY_PATTERNS = [
    "__main__.py",
    "conftest.py",
    "manage.py",
    "setup.py",
    "cli.py",
    "wsgi.py",
    "asgi.py",
]


def _is_entry_file(filepath: str) -> bool:
    """True if file matches any entry-point pattern."""
    r = rel_to_project(filepath)
    return any(p in r for p in _ENTRY_PATTERNS)


def _is_candidate(node: ast.AST) -> bool:
    """True if an AST node is a top-level private function worth flagging."""
    if not isinstance(node, FUNCTION_NODES):
        return False
    name = node.name
    if not name.startswith("_"):
        return False
    if name.startswith("__") and name.endswith("__"):
        return False
    if node.decorator_list:
        return False
    loc = (node.end_lineno or node.lineno) - node.lineno + 1
    if loc <= 3:
        return False
    return True


def _parse_file_tree(filepath: str) -> ast.AST | None:
    content = read_file_text(filepath)
    if content is None:
        return None
    try:
        return parse_python_ast(content, filename=filepath)
    except SyntaxError:
        return None


def _collect_reference_names(tree: ast.AST) -> set[str]:
    refs: set[str] = set()
    for node in walk_nodes(tree):
        if isinstance(node, ast.Name):
            refs.add(node.id)
        elif isinstance(node, ast.Attribute):
            refs.add(node.attr)
        elif isinstance(node, IMPORT_NODES):
            for alias in node.names or []:
                refs.add(alias.name)
    return refs


def _collect_file_candidates(
    filepath: str, tree: ast.AST
) -> list[tuple[str, str, int, int]]:
    if is_test_file(filepath) or _is_entry_file(filepath):
        return []
    candidates: list[tuple[str, str, int, int]] = []
    for node in ast.iter_child_nodes(tree):
        if _is_candidate(node):
            loc = (node.end_lineno or node.lineno) - node.lineno + 1
            candidates.append(
                (rel_to_project(filepath), node.name, node.lineno, loc)
            )
    return candidates


def detect_uncalled_functions(
    path: Path,
    graph: dict,
) -> tuple[list[dict], int]:
    """Find underscore-prefixed top-level functions with zero references.

    Returns ``(entries, total_files_checked)`` — every project file the
    detector evaluated, matching the denominator contract scoring assumes.
    """
    project_files = [f for f in graph if f.endswith(".py")]
    if not project_files:
        return [], 0

    refs: set[str] = set()
    candidates: list[tuple[str, str, int, int]] = []
    for filepath in project_files:
        tree = _parse_file_tree(filepath)
        if tree is None:
            continue
        refs.update(_collect_reference_names(tree))
        candidates.extend(_collect_file_candidates(filepath, tree))

    entries = [
        {"file": rfile, "name": name, "line": line, "loc": loc}
        for rfile, name, line, loc in candidates
        if name not in refs
    ]

    return sorted(entries, key=lambda e: -e["loc"]), len(project_files)
