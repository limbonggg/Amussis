"""Cross-module private import detection for Python."""

from __future__ import annotations

import ast
import logging
import os
from pathlib import Path

from amussis.base.discovery.file_paths import rel_to_project
from amussis.base.discovery.paths import get_project_root

from amussis.base.discovery.source import read_file_text
from amussis.languages.python._ast_cache import parse_python_ast, walk_nodes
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


def _is_test_file(filepath: str) -> bool:
    """True when a file path clearly points to test code."""
    normalized = filepath.replace("\\", "/")
    basename = os.path.basename(normalized)
    if basename.startswith("test_") or basename.endswith("_test.py"):
        return True
    markers = ("/tests/", "/test/", "/__tests__/", "/fixtures/")
    padded = f"/{normalized}/"
    return any(marker in padded for marker in markers)


def detect_private_imports(
    dep_graph: dict,
    zone_map=None,
    file_finder=None,
    path: Path | None = None,
) -> tuple[list[dict], int]:
    """Find _private symbols imported across module boundaries."""
    del file_finder, path
    entries: list[dict] = []
    files_checked = 0
    project_files = set(dep_graph.keys()) if dep_graph else set()

    for filepath in dep_graph:
        if not filepath.endswith(".py"):
            continue
        if _is_test_file(filepath):
            continue

        basename = os.path.basename(filepath)
        is_test = basename.startswith("test_") or basename.endswith("_test.py")

        if zone_map is not None:
            zone = zone_map.get(filepath)
            if zone == Zone.PRODUCTION:
                zone = zone_map.get(rel_to_project(filepath))
            if zone in EXCLUDED_ZONES:
                continue

        content = read_file_text(filepath)
        if content is None:
            continue

        files_checked += 1

        try:
            tree = parse_python_ast(content, filename=filepath)
        except SyntaxError as exc:
            logger.debug(
                "Skipping unparseable python file %s in private-import detector: %s",
                filepath,
                exc,
            )
            continue

        for ast_node in walk_nodes(tree):
            if isinstance(ast_node, ast.ImportFrom):
                if ast_node.module is None or ast_node.names is None:
                    continue

                target_files = _resolve_import_target(
                    filepath,
                    ast_node.module,
                    ast_node.level or 0,
                    [alias.name for alias in ast_node.names],
                    project_files,
                    dep_graph,
                )

                for alias in ast_node.names:
                    name = alias.name
                    if not name.startswith("_") or _is_dunder(name):
                        continue

                    for target in target_files.get(name, ()):
                        if _same_package(filepath, target):
                            continue
                        if is_test and _is_conftest_import(filepath, target):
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
    resolved: dict[str, list[str]] = {name: [] for name in names}
    if not source_imports or not module_path:
        return resolved

    candidates = sorted(
        imp_file
        for imp_file in source_imports
        if project_files is None or imp_file in project_files
    )
    parts = tuple(p for p in module_path.split(".") if p)
    if not parts:
        return resolved

    if level:
        anchor = get_project_root()

        def _anchored_parts(filepath: str) -> tuple[str, ...]:
            path = Path(filepath)
            if not path.is_absolute():
                path = anchor / path
            return tuple(
                part for part in path.parts if part not in (os.sep, os.altsep)
            )

        base_parts = list(_anchored_parts(source_file))[:-1]
        for _ in range(level - 1):
            if base_parts:
                base_parts.pop()
        expected = tuple(base_parts) + parts

        def _anchored_module_parts(filepath: str) -> tuple[str, ...]:
            path = Path(filepath)
            if not path.is_absolute():
                path = anchor / path
            normalized = os.path.normpath(str(path))
            if normalized.endswith(".py"):
                normalized = normalized[:-3]
            if os.path.basename(normalized) == "__init__":
                normalized = os.path.dirname(normalized)
            return tuple(
                part for part in Path(normalized).parts if part not in (os.sep, os.altsep)
            )

        for imp_file in candidates:
            comps = _anchored_module_parts(imp_file)
            for name in names:
                if comps == expected or comps == expected + (name,):
                    resolved[name].append(imp_file)
        return resolved

    wanted = parts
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
