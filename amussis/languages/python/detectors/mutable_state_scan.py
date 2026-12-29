"""File scanning and stale-import detection for mutable state detector."""

from __future__ import annotations

import ast
import logging
from pathlib import Path

from amussis.base.discovery.source import find_py_files
from amussis.languages.python._source_cache import read_python_source
from amussis.languages.python._ast_cache import (
    FUNCTION_NODES,
    parse_python_ast,
    walk_nodes,
)
from amussis.languages.python.detectors.mutable_state_ast import (
    _collect_module_level_mutables,
    _detect_in_module,
)

logger = logging.getLogger(__name__)


def _parse_python_file(filepath: str, *, log_context: str) -> ast.Module | None:
    """Read and parse a Python source file; return ``None`` on recoverable errors."""
    content = read_python_source(filepath)
    if content is None:
        logger.debug("Skipping unreadable python file %s in %s", filepath, log_context)
        return None

    try:
        return parse_python_ast(content, filename=filepath)
    except SyntaxError as exc:
        logger.debug("Skipping unparseable python file %s in %s: %s", filepath, log_context, exc)
        return None


def _module_matches_source(module: str, source_module: str) -> bool:
    return (
        module == source_module
        or module.endswith(f".{source_module}")
        or source_module.endswith(f".{module}")
    )


def _matching_mutated_name_sets(
    module: str, mutated_names: dict[str, set[str]]
) -> list[set[str]]:
    matched: list[set[str]] = []
    for source_module, names in mutated_names.items():
        if _module_matches_source(module, source_module):
            matched.append(names)
    return matched


def _stale_import_entry(
    filepath: str, module: str, alias_name: str, line: int
) -> dict:
    return {
        "file": filepath,
        "name": alias_name,
        "line": line,
        "mutation_lines": [],
        "mutation_count": 0,
        "confidence": "high",
        "summary": (
            f"'from {module} import {alias_name}' creates stale binding - "
            f"'{alias_name}' is reassigned at runtime. Import the module instead."
        ),
    }


def _collect_stale_import_entries(
    filepath: str,
    node: ast.ImportFrom,
    mutated_names: dict[str, set[str]],
    entries: list[dict],
) -> None:
    module = node.module or ""
    for names in _matching_mutated_name_sets(module, mutated_names):
        for alias in node.names:
            if alias.name in names:
                entries.append(
                    _stale_import_entry(
                        filepath, module, alias.name, node.lineno
                    )
                )


def _detect_stale_imports(
    path: Path,
    mutated_names: dict[str, set[str]],
    entries: list[dict],
) -> None:
    """Detect ``from X import mutable_name`` that creates a stale binding."""
    files = find_py_files(path)

    for filepath in files:
        tree = _parse_python_file(filepath, log_context="stale-import pass")
        if tree is None:
            continue

        for node in walk_nodes(tree):
            if isinstance(node, ast.ImportFrom):
                _collect_stale_import_entries(
                    filepath, node, mutated_names, entries
                )


def _function_global_names(node: ast.AST) -> set[str]:
    names: set[str] = set()
    for child in walk_nodes(node):
        if isinstance(child, ast.Global):
            names.update(child.names)
    return names


def _module_reassigned_mutables(
    tree: ast.Module, mutables: dict[str, int]
) -> set[str]:
    reassigned: set[str] = set()
    for node in walk_nodes(tree):
        if not isinstance(node, FUNCTION_NODES):
            continue
        for name in _function_global_names(node):
            if name in mutables:
                reassigned.add(name)
    return reassigned


def _module_path_for_file(filepath: str) -> str:
    module_path = filepath.replace("/", ".").replace("\\", ".")
    if module_path.endswith(".py"):
        module_path = module_path[:-3]
    return module_path


def detect_global_mutable_config(path: Path) -> tuple[list[dict], int]:
    """Detect module-level mutable state that gets modified from functions.

    Also detects stale import bindings: other modules that `from X import name`
    a mutable that gets reassigned, which creates a stale copy.

    Returns (entries, total_files_checked).
    """
    files = find_py_files(path)
    entries: list[dict] = []
    mutated_names: dict[str, set[str]] = {}

    for filepath in files:
        tree = _parse_python_file(filepath, log_context="mutable-state pass")
        if tree is None:
            continue

        _detect_in_module(filepath, tree, entries)

        mutables = _collect_module_level_mutables(tree)
        if not mutables:
            continue
        reassigned = _module_reassigned_mutables(tree, mutables)
        if reassigned:
            mutated_names[_module_path_for_file(filepath)] = reassigned

    if mutated_names:
        _detect_stale_imports(path, mutated_names, entries)

    return entries, len(files)


__all__ = [
    "_detect_stale_imports",
    "detect_global_mutable_config",
]
