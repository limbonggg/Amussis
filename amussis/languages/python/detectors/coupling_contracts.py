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


def _is_self_name(node: ast.expr) -> bool:
    return isinstance(node, ast.Name) and node.id == "self"


def _record_self_attribute(
    child: ast.Attribute, reads: set[str], writes: set[str]
) -> None:
    if not _is_self_name(child.value):
        return
    if isinstance(child.ctx, ast.Load):
        reads.add(child.attr)
    elif isinstance(child.ctx, _STORE_OR_DEL_NODES):
        writes.add(child.attr)


def _setattr_self_attr(child: ast.Call) -> str | None:
    if not isinstance(child.func, ast.Name) or child.func.id != "setattr":
        return None
    if len(child.args) < 2:
        return None
    if not _is_self_name(child.args[0]):
        return None
    name_arg = child.args[1]
    if not isinstance(name_arg, ast.Constant) or not isinstance(name_arg.value, str):
        return None
    return name_arg.value


def _record_self_child(
    child: ast.AST, reads: set[str], writes: set[str]
) -> None:
    if isinstance(child, ast.Attribute):
        _record_self_attribute(child, reads, writes)
        return
    if isinstance(child, ast.Call):
        attr = _setattr_self_attr(child)
        if attr is not None:
            writes.add(attr)


def _collect_self_attrs(node: ast.ClassDef) -> tuple[set[str], set[str]]:
    reads: set[str] = set()
    writes: set[str] = set()
    for stmt in node.body:
        if not isinstance(stmt, FUNCTION_NODES):
            continue
        for child in walk_nodes(stmt):
            _record_self_child(child, reads, writes)
    return reads, writes


def _required_self_attrs(node: ast.ClassDef) -> set[str]:
    declared = _class_declared_contract_attrs(node)
    reads, writes = _collect_self_attrs(node)
    return {
        name
        for name in (reads - writes - declared)
        if name and not name.startswith("__") and name not in _IGNORED_SELF_ATTRS
    }


def _mixin_entry(
    filepath: str, node: ast.ClassDef, *, min_required_attrs: int
) -> dict | None:
    required = _required_self_attrs(node)
    if len(required) < min_required_attrs:
        return None
    if _class_has_explicit_protocol(node):
        return None
    return {
        "file": filepath,
        "class": node.name,
        "line": node.lineno,
        "required_attrs": sorted(required),
        "required_count": len(required),
    }


def _mixin_entries_in_tree(
    filepath: str, tree: ast.Module, *, min_required_attrs: int
) -> list[dict]:
    entries: list[dict] = []
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        if not _is_mixin_candidate(filepath, node.name):
            continue
        entry = _mixin_entry(filepath, node, min_required_attrs=min_required_attrs)
        if entry is not None:
            entries.append(entry)
    return entries


def _parse_file_tree(filepath: str) -> ast.Module | None:
    full = Path(filepath) if Path(filepath).is_absolute() else get_project_root() / filepath
    content = read_python_source(str(full))
    if content is None:
        return None
    try:
        return parse_python_ast(content, filename=str(full))
    except SyntaxError:
        return None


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
        tree = _parse_file_tree(filepath)
        if tree is None:
            continue
        entries.extend(
            _mixin_entries_in_tree(
                filepath, tree, min_required_attrs=min_required_attrs
            )
        )
    entries.sort(key=lambda item: (-item["required_count"], item["file"], item["class"]))
    return entries, len(files)


__all__ = ["detect_implicit_mixin_contracts"]
