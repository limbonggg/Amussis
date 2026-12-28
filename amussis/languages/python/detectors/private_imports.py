"""Cross-module private import detection for Python."""

from __future__ import annotations

import ast
import logging
import os
from pathlib import Path

from amussis.base.discovery.file_paths import rel_to_project
from amussis.base.discovery.paths import get_project_root

from amussis.languages.python._source_cache import read_python_source
from amussis.languages.python._ast_cache import parse_python_ast, walk_nodes
from amussis.languages.python._zones import is_test_basename, is_test_file
from amussis.engine.contracts.zones import EXCLUDED_ZONES, Zone

logger = logging.getLogger(__name__)


def _is_dunder(name: str) -> bool:
    """True for __dunder__ names (legitimate cross-module access)."""
    return name.startswith("__") and name.endswith("__")


def _module_of(filepath: str) -> str:
    """Return the immediate parent package (directory) of a file."""
    return os.path.dirname(filepath)


def _same_package(file_a: str, file_b: str) -> bool:
    """True if two files share the same immediate parent directory."""
    return _module_of(file_a) == _module_of(file_b)


def _is_conftest_import(source_file: str, target_file: str) -> bool:
    """True if a test file imports from conftest (legitimate)."""
    return os.path.basename(target_file) == "conftest.py"


def _excluded_by_zone(filepath: str, zone_map) -> bool:
    if zone_map is None:
        return False
    zone = zone_map.get(filepath)
    if zone == Zone.PRODUCTION:
        zone = zone_map.get(rel_to_project(filepath))
    return zone in EXCLUDED_ZONES


def _skipped_source(filepath: str, zone_map) -> bool:
    if not filepath.endswith(".py"):
        return True
    if is_test_file(filepath):
        return True
    return _excluded_by_zone(filepath, zone_map)


def _parse_imports_tree(content: str, filepath: str):
    try:
        return parse_python_ast(content, filename=filepath)
    except SyntaxError as exc:
        logger.debug(
            "Skipping unparseable python file %s in private-import detector: %s",
            filepath,
            exc,
        )
        return None


def _is_cross_module_target(filepath: str, target: str, *, is_test: bool) -> bool:
    if _same_package(filepath, target):
        return False
    if is_test and _is_conftest_import(filepath, target):
        return False
    return True


def _private_import_entries(
    filepath: str,
    ast_node: ast.ImportFrom,
    target_files: dict[str, list[str]],
    *,
    is_test: bool,
) -> list[dict]:
    entries: list[dict] = []
    for alias in ast_node.names:
        name = alias.name
        if not name.startswith("_") or _is_dunder(name):
            continue
        for target in target_files.get(name, ()):
            if not _is_cross_module_target(filepath, target, is_test=is_test):
                continue
            rfile = rel_to_project(filepath)
            rtarget = rel_to_project(target)
            entries.append(
                {
                    "file": rfile,
                    "name": f"{name}::from::{rtarget}",
                    "tier": 3,
                    "confidence": "medium",
                    "summary": (
                        f"Cross-module private import: `{name}` "
                        f"from {rtarget}"
                    ),
                    "detail": {
                        "symbol": name,
                        "source_file": rfile,
                        "target_file": rtarget,
                        "source_module": ast_node.module,
                    },
                }
            )
    return entries


def _module_import_entries(
    filepath: str,
    ast_node: ast.ImportFrom,
    project_files: set[str],
    dep_graph: dict,
    *,
    is_test: bool,
) -> list[dict]:
    if ast_node.module is None or ast_node.names is None:
        return []
    target_files = _resolve_import_target(
        filepath,
        ast_node.module,
        ast_node.level or 0,
        [alias.name for alias in ast_node.names],
        project_files,
        dep_graph,
    )
    return _private_import_entries(filepath, ast_node, target_files, is_test=is_test)


def detect_private_imports(
    dep_graph: dict,
    zone_map=None,
) -> tuple[list[dict], int]:
    """Find _private symbols imported across module boundaries."""
    entries: list[dict] = []
    files_checked = 0
    project_files = set(dep_graph.keys()) if dep_graph else set()

    for filepath in dep_graph:
        if _skipped_source(filepath, zone_map):
            continue
        content = read_python_source(filepath)
        if content is None:
            continue
        files_checked += 1
        tree = _parse_imports_tree(content, filepath)
        if tree is None:
            continue
        is_test = is_test_basename(os.path.basename(filepath))
        for ast_node in walk_nodes(tree):
            if not isinstance(ast_node, ast.ImportFrom):
                continue
            entries.extend(
                _module_import_entries(
                    filepath, ast_node, project_files, dep_graph, is_test=is_test
                )
            )

    return entries, files_checked


def _path_parts(filepath: str, anchor: Path | None = None) -> tuple[str, ...]:
    """Path components of *filepath*, optionally anchored at *anchor*.

    Relative keys are joined onto *anchor* (the project root) first, matching
    how ``resolve_path`` interprets discovery keys. Separator components are
    dropped so absolute and anchored-relative spellings compare cleanly.
    """
    path = Path(filepath)
    if anchor is not None and not path.is_absolute():
        path = anchor / path
    return tuple(part for part in path.parts if part not in (os.sep, os.altsep))


def _module_components(filepath: str, anchor: Path | None = None) -> tuple[str, ...]:
    """Path components of the module a file represents.

    Strips a trailing ``.py`` and a trailing ``__init__`` so ``pkg/io.py``
    and ``pkg/io/__init__.py`` both yield ``("pkg", "io")``.
    """
    normalized = os.path.normpath(str(Path(filepath) if anchor is None else anchor / filepath) if not Path(filepath).is_absolute() else filepath)
    if normalized.endswith(".py"):
        normalized = normalized[:-3]
    if os.path.basename(normalized) == "__init__":
        normalized = os.path.dirname(normalized)
    return tuple(
        part for part in Path(normalized).parts if part not in (os.sep, os.altsep)
    )


def _resolve_relative_targets(
    candidates: list[str],
    names: list[str],
    source_file: str,
    level: int,
    parts: tuple[str, ...],
) -> dict[str, list[str]]:
    anchor = get_project_root()

    def _anchored_parts(filepath: str) -> tuple[str, ...]:
        return _path_parts(filepath, anchor)

    def _anchored_module_parts(filepath: str) -> tuple[str, ...]:
        return _module_components(filepath, anchor)

    base_parts = list(_anchored_parts(source_file))[:-1]
    for _ in range(level - 1):
        if base_parts:
            base_parts.pop()
    expected = tuple(base_parts) + parts
    resolved: dict[str, list[str]] = {name: [] for name in names}
    for imp_file in candidates:
        comps = _anchored_module_parts(imp_file)
        for name in names:
            if comps == expected or comps == expected + (name,):
                resolved[name].append(imp_file)
    return resolved


def _resolve_absolute_targets(
    candidates: list[str],
    names: list[str],
    wanted: tuple[str, ...],
) -> dict[str, list[str]]:
    resolved: dict[str, list[str]] = {name: [] for name in names}
    width = len(wanted)
    for imp_file in candidates:
        comps = _module_components(imp_file)
        if comps[-width:] == wanted:
            for name in names:
                resolved[name].append(imp_file)
            continue
        for name in names:
            if comps[-(width + 1) :] == wanted + (name,):
                resolved[name].append(imp_file)
    return resolved


def _resolve_import_target(
    source_file: str,
    module_path: str,
    level: int,
    names: list[str],
    project_files: set[str] | None,
    dep_graph: dict,
) -> dict[str, list[str]]:
    """Resolve a ``from <module> import <names>`` to dep-graph files.

    Returns ``{name: [files]}``: the file backing the module itself (a symbol
    import) plus, per name, any ``<module>.<name>`` submodule file the graph
    recorded. Relative imports (``level`` > 0) resolve by walking up from the
    importing file exactly like Python does; absolute imports match on whole
    path components, never substrings.
    """
    source_imports = dep_graph.get(source_file, {}).get("imports", set())
    if not source_imports or not module_path:
        return {name: [] for name in names}
    candidates = sorted(
        imp_file
        for imp_file in source_imports
        if project_files is None or imp_file in project_files
    )
    parts = tuple(p for p in module_path.split(".") if p)
    if not parts:
        return {name: [] for name in names}
    if level:
        return _resolve_relative_targets(
            candidates, names, source_file, level, parts
        )
    return _resolve_absolute_targets(candidates, names, parts)
