"""Python facade detection helpers."""

from __future__ import annotations

import ast
from pathlib import Path

from amussis.base.discovery.file_paths import count_lines
from amussis.languages._framework.facade_common import (
    facade_tier_confidence,
    detect_reexport_facades_common,
)
from amussis.languages.python._ast_cache import IMPORT_NODES, parse_python_ast
from amussis.languages.python._source_cache import read_python_source


def _facade_import_names(node: ast.stmt) -> list[str]:
    if isinstance(node, ast.ImportFrom):
        if node.module and node.module != "__future__":
            return [node.module]
        return []
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    return []


def _is_dunder_all_assign(node: ast.stmt) -> bool:
    return (
        isinstance(node, ast.Assign)
        and len(node.targets) == 1
        and isinstance(node.targets[0], ast.Name)
        and node.targets[0].id == "__all__"
    )


def _facade_body_imports(body: list[ast.stmt]) -> list[str] | None:
    imports_from: list[str] = []
    for node in body:
        if isinstance(node, IMPORT_NODES):
            imports_from.extend(_facade_import_names(node))
            continue
        if isinstance(node, ast.Expr) and isinstance(
            node.value, ast.Constant | ast.JoinedStr
        ):
            continue
        if _is_dunder_all_assign(node):
            continue
        return None
    return imports_from or None


def detect_py_facade(filepath: str) -> dict | None:
    """Return the re-export payload when *filepath* is a pure facade, else None."""
    content = read_python_source(filepath)
    if content is None:
        return None
    try:
        tree = parse_python_ast(content, filename=filepath)
    except SyntaxError:
        return None

    if not tree.body:
        return None

    imports_from = _facade_body_imports(tree.body)
    if not imports_from:
        return None

    loc = len(content.splitlines())
    return {"imports_from": imports_from, "loc": loc}


def detect_reexport_facades(
    graph: dict,
) -> tuple[list[dict], int]:
    """Detect Python re-export facade files and directories."""
    entries, total_checked = detect_reexport_facades_common(
        graph,
        is_facade_fn=detect_py_facade,
    )

    facade_files = {e["file"] for e in entries}
    _detect_facade_directories(graph, facade_files, entries)
    return sorted(
        entries, key=lambda e: (e["kind"], e["importers"], -e["loc"])
    ), total_checked


def _group_graph_by_directory(graph: dict) -> dict[str, list[str]]:
    by_dir: dict[str, list[str]] = {}
    for filepath in graph:
        parent = str(Path(filepath).parent)
        by_dir.setdefault(parent, []).append(filepath)
    return by_dir


def _facade_directory_init(
    dirpath: str, files: list[str], graph: dict, facade_files: set[str]
) -> str | None:
    init_file = str(Path(dirpath) / "__init__.py")
    if init_file not in graph or init_file not in facade_files:
        return None
    non_init_files = [f for f in files if not f.endswith("__init__.py")]
    if not non_init_files:
        return None
    if not all(f in facade_files for f in non_init_files):
        return None
    return init_file


def _detect_facade_directories(
    graph: dict,
    facade_files: set[str],
    entries: list[dict],
):
    """Detect Python package directories where all modules are facades."""
    by_dir = _group_graph_by_directory(graph)
    for dirpath, files in by_dir.items():
        init_file = _facade_directory_init(dirpath, files, graph, facade_files)
        if init_file is None:
            continue

        dir_importers = graph[init_file].get("importer_count", 0)
        tier, confidence = facade_tier_confidence(dir_importers)
        total_loc = sum(count_lines(Path(f)) for f in files if Path(f).exists())

        entries.append(
            {
                "file": dirpath,
                "loc": total_loc,
                "importers": dir_importers,
                "imports_from": [],
                "kind": "directory",
                "file_count": len(files),
                "tier": tier,
                "confidence": confidence,
            }
        )
