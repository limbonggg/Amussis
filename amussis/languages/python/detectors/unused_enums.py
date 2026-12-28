"""Detect enum classes with zero external imports."""

from __future__ import annotations

import ast
import logging
from pathlib import Path

from amussis.base.discovery.file_paths import rel_to_project

from amussis.base.discovery.source import find_py_files
from amussis.languages.python._source_cache import read_python_source
from amussis.languages.python._ast_cache import parse_python_ast, walk_nodes

logger = logging.getLogger(__name__)

_ENUM_BASES = {"StrEnum", "IntEnum", "Enum"}


def _is_enum_class(node: ast.ClassDef) -> bool:
    return any(
        (isinstance(b, ast.Name) and b.id in _ENUM_BASES)
        or (isinstance(b, ast.Attribute) and b.attr in _ENUM_BASES)
        for b in node.bases
    )


def _enum_member_count(node: ast.ClassDef) -> int:
    return sum(
        1
        for child in node.body
        if isinstance(child, ast.Assign)
        and any(isinstance(t, ast.Name) for t in child.targets)
    )


def _collect_enums(tree: ast.Module) -> list[dict]:
    enums: list[dict] = []
    for node in walk_nodes(tree):
        if not isinstance(node, ast.ClassDef) or not _is_enum_class(node):
            continue
        enums.append({
            "name": node.name,
            "line": node.lineno,
            "member_count": _enum_member_count(node),
        })
    return enums


def _collect_imports(tree: ast.Module) -> set[str]:
    imported: set[str] = set()
    for node in walk_nodes(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                imported.add(alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[-1])
    return imported


def _scan_files(
    path: Path, files: list[str]
) -> tuple[dict[str, list[dict]], dict[str, set[str]]]:
    enum_defs: dict[str, list[dict]] = {}
    imports_by_file: dict[str, set[str]] = {}
    for filepath in files:
        p = Path(filepath) if Path(filepath).is_absolute() else path / filepath
        content = read_python_source(str(p))
        if content is None:
            logger.debug("Skipping unreadable python source %s", filepath)
            continue
        try:
            tree = parse_python_ast(content, filename=filepath)
        except SyntaxError as exc:
            logger.debug("Skipping unparsable python source %s: %s", filepath, exc)
            continue
        file_enums = _collect_enums(tree)
        if file_enums:
            enum_defs[filepath] = file_enums
        imports_by_file[filepath] = _collect_imports(tree)
    return enum_defs, imports_by_file


def _externally_imported_names(
    enum_defs: dict[str, list[dict]],
    imports_by_file: dict[str, set[str]],
) -> set[str]:
    all_enum_names: dict[str, list[str]] = {}
    for filepath, defs in enum_defs.items():
        for d in defs:
            all_enum_names.setdefault(d["name"], []).append(filepath)
    externally_imported: set[str] = set()
    for filepath, imported in imports_by_file.items():
        for name in imported:
            if name in all_enum_names and filepath not in all_enum_names[name]:
                externally_imported.add(name)
    return externally_imported


def _unused_enum_entries(
    enum_defs: dict[str, list[dict]], externally_imported: set[str]
) -> list[dict]:
    entries: list[dict] = []
    for filepath, defs in enum_defs.items():
        rpath = rel_to_project(filepath)
        for d in defs:
            if d["name"] not in externally_imported:
                entries.append({
                    "file": rpath,
                    "name": d["name"],
                    "line": d["line"],
                    "member_count": d["member_count"],
                })
    return entries


def detect_unused_enums(path: Path) -> tuple[list[dict], int]:
    """Find enum classes that are never imported by any other file.

    Returns ``(entries, total_files_checked)``.
    Each entry has: file, name, line, member_count.
    """
    files = find_py_files(path)
    enum_defs, imports_by_file = _scan_files(path, files)
    if not enum_defs:
        return [], len(files)
    externally_imported = _externally_imported_names(enum_defs, imports_by_file)
    return _unused_enum_entries(enum_defs, externally_imported), len(files)


__all__ = ["detect_unused_enums"]
