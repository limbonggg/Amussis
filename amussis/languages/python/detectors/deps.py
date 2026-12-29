"""Python import graph builder — parses import/from statements, resolves to files."""

from __future__ import annotations

import ast
import logging
from collections import defaultdict
from pathlib import Path
from typing import Any

from amussis.base.discovery.file_paths import resolve_path

from amussis.base.discovery.source import find_py_files
from amussis.base.discovery.paths import get_project_root
from amussis.languages.python._ast_cache import (
    FUNCTION_OR_CLASS_NODES,
    IMPORT_NODES,
    parse_python_ast,
    walk_nodes,
)
from amussis.engine.detectors.graph import finalize_graph
from amussis.languages.python._source_cache import read_python_source
from amussis.languages.python.detectors.deps_dynamic import (
    find_python_dynamic_imports,
)
from amussis.languages.python.detectors.deps_resolution import (
    ResolutionCacheScope,
    resolve_python_from_import as _resolve_python_from_import,
)
from amussis.languages.python.detectors.deps_resolution import (
    resolve_python_import as _resolve_python_import,
)

logger = logging.getLogger(__name__)


def _is_type_checking_guard(node: ast.If) -> bool:
    """Return True if an ``if`` node tests ``TYPE_CHECKING`` or ``typing.TYPE_CHECKING``."""
    test = node.test
    if isinstance(test, ast.Name) and test.id == "TYPE_CHECKING":
        return True
    if (
        isinstance(test, ast.Attribute)
        and test.attr == "TYPE_CHECKING"
        and isinstance(test.value, ast.Name)
        and test.value.id == "typing"
    ):
        return True
    return False


def build_dep_graph(
    path: Path,
) -> dict[str, dict[str, Any]]:
    """Build a dependency graph for Python files.

    Uses ast.parse for reliable import extraction (handles multi-line imports,
    parenthesized imports, aliases, etc.).

    Returns ``{resolved_path: {"imports": set, "importers": set,
    "deferred_imports": set, "import_count": int, "importer_count": int}}``.
    ``deferred_imports`` is the subset of ``imports`` that comes from inside
    a function/class or an ``if TYPE_CHECKING:`` block.
    """
    py_files = find_py_files(path)

    graph: dict[str, dict] = defaultdict(
        lambda: {
            "imports": set(),
            "importers": set(),
            "deferred_imports": set(),
        }
    )

    with ResolutionCacheScope():
        _collect_graph_edges(py_files, path, graph)

    return finalize_graph(dict(graph))


def _load_parsed_file(filepath: str) -> ast.Module | None:
    abs_path = (
        filepath if Path(filepath).is_absolute() else str(get_project_root() / filepath)
    )
    try:
        content = read_python_source(abs_path)
        if content is None:
            logger.debug(
                "Skipping unreadable python file %s in deps detector", filepath
            )
            return None
        return parse_python_ast(content, filename=abs_path)
    except SyntaxError as exc:
        logger.debug(
            "Skipping unreadable/unparseable python file %s in deps detector: %s",
            filepath,
            exc,
        )
        return None


def _top_level_scopes(tree: ast.Module) -> list[tuple[int, int]]:
    scopes: list[tuple[int, int]] = []
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, FUNCTION_OR_CLASS_NODES):
            end = getattr(node, "end_lineno", node.lineno)
            scopes.append((node.lineno, end))
        elif isinstance(node, ast.If) and _is_type_checking_guard(node):
            end = getattr(node, "end_lineno", node.lineno)
            scopes.append((node.lineno, end))
    return scopes


def _record_edge(
    graph: dict[str, dict],
    source_resolved: str,
    target: str,
    *,
    deferred: bool,
) -> None:
    graph[source_resolved]["imports"].add(target)
    graph[target]["importers"].add(source_resolved)
    if deferred:
        graph[source_resolved]["deferred_imports"].add(target)


def _record_import_node(
    node: ast.AST,
    *,
    filepath: str,
    path: Path,
    graph: dict[str, dict],
    source_resolved: str,
    deferred: bool,
) -> None:
    if isinstance(node, ast.ImportFrom):
        dots = "." * (node.level or 0)
        module = node.module or ""
        import_names = ", ".join(a.name for a in node.names)
        targets = _resolve_python_from_import(
            dots + module, import_names, filepath, path
        )
        for target in targets:
            _record_edge(graph, source_resolved, target, deferred=deferred)
    elif isinstance(node, ast.Import):
        for alias in node.names:
            target = _resolve_python_import(alias.name, filepath, path)
            if target:
                _record_edge(graph, source_resolved, target, deferred=deferred)


def _collect_graph_edges(
    py_files: list[str],
    path: Path,
    graph: dict[str, dict],
) -> None:
    """Walk every python file's imports and record resolved edges into ``graph``."""
    for filepath in py_files:
        tree = _load_parsed_file(filepath)
        if tree is None:
            continue

        source_resolved = resolve_path(filepath)
        graph[source_resolved]

        top_level_scopes = _top_level_scopes(tree)
        for node in walk_nodes(tree):
            if not isinstance(node, IMPORT_NODES):
                continue

            is_deferred = any(
                start <= node.lineno <= end for start, end in top_level_scopes
            )
            _record_import_node(
                node,
                filepath=filepath,
                path=path,
                graph=graph,
                source_resolved=source_resolved,
                deferred=is_deferred,
            )


__all__ = ["build_dep_graph", "find_python_dynamic_imports"]
