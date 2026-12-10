"""Implicit mixin self-contract coupling detector."""

from __future__ import annotations

import ast
from pathlib import Path

from amussis.base.discovery.source import find_py_files
from amussis.languages.python._ast_cache import (
    FUNCTION_NODES,
    parse_python_ast,
    walk_nodes,
)
from amussis.base.discovery.paths import get_project_root
from amussis.languages.python._source_cache import read_python_source

_IGNORED_SELF_ATTRS = {"logger"}
_STORE_OR_DEL_NODES: tuple[type[ast.AST], ...] = (ast.Store, ast.Del)


def _base_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Subscript):
        return _base_name(node.value)
    return ""


def _is_mixin_candidate(filepath: str, class_name: str) -> bool:
    if class_name.endswith("Mixin"):
        return True
    normalized = filepath.replace("\\", "/")
    return "/phases/" in normalized


def _class_declared_contract_attrs(node: ast.ClassDef) -> set[str]:
    declared: set[str] = set()
    for stmt in node.body:
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
            declared.add(stmt.target.id)
        elif isinstance(stmt, FUNCTION_NODES):
            declared.add(stmt.name)
    return declared


def _class_has_explicit_protocol(node: ast.ClassDef) -> bool:
    return any(_base_name(base).endswith("Protocol") for base in node.bases)


def _collect_self_attrs(node: ast.ClassDef) -> tuple[set[str], set[str]]:
    reads: set[str] = set()
    writes: set[str] = set()
    for stmt in node.body:
        if not isinstance(stmt, FUNCTION_NODES):
            continue
        for child in walk_nodes(stmt):
            if isinstance(child, ast.Attribute):
                if isinstance(child.value, ast.Name) and child.value.id == "self":
                    if isinstance(child.ctx, ast.Load):
                        reads.add(child.attr)
                    elif isinstance(child.ctx, _STORE_OR_DEL_NODES):
                        writes.add(child.attr)
            elif isinstance(child, ast.Call):
                if (
                    isinstance(child.func, ast.Name)
                    and child.func.id == "setattr"
                    and len(child.args) >= 2
                    and isinstance(child.args[0], ast.Name)
                    and child.args[0].id == "self"
                    and isinstance(child.args[1], ast.Constant)
                    and isinstance(child.args[1].value, str)
                ):
                    writes.add(child.args[1].value)
    return reads, writes


def detect_implicit_mixin_contracts(
    path: Path, *, min_required_attrs: int = 3
) -> tuple[list[dict], int]:
    """Detect mixin-like classes that rely on undeclared host self-attributes.

    Returns ``(entries, total_files_checked)`` — every file the detector
    evaluated, not the mixin-candidate classes, matching the denominator
    contract scoring potentials assume.
    """
    entries: list[dict] = []

    files = find_py_files(path)
    for filepath in files:
        full = Path(filepath) if Path(filepath).is_absolute() else get_project_root() / filepath
        content = read_python_source(str(full))
        if content is None:
            continue
        try:
            tree = parse_python_ast(content, filename=str(full))
        except SyntaxError:
            continue

        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            if not _is_mixin_candidate(filepath, node.name):
                continue
            declared = _class_declared_contract_attrs(node)
            reads, writes = _collect_self_attrs(node)
            required = {
                name
                for name in (reads - writes - declared)
                if name and not name.startswith("__") and name not in _IGNORED_SELF_ATTRS
            }
            if len(required) < min_required_attrs:
                continue

            if _class_has_explicit_protocol(node):
                continue

            entries.append(
                {
                    "file": filepath,
                    "class": node.name,
                    "line": node.lineno,
                    "required_attrs": sorted(required),
                    "required_count": len(required),
                }
            )

    entries.sort(key=lambda item: (-item["required_count"], item["file"], item["class"]))
    return entries, len(files)


__all__ = ["detect_implicit_mixin_contracts"]
