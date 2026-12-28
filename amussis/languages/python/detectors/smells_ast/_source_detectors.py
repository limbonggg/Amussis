"""Detectors that operate on raw source content or import targets."""

from __future__ import annotations

import ast
import logging
import re
from pathlib import Path

from amussis.base.discovery.paths import is_within
from amussis.languages.python._source_cache import read_python_source
from amussis.languages.python._ast_cache import (
    FUNCTION_NODES,
    parse_python_ast,
    walk_nodes,
)

logger = logging.getLogger(__name__)

ConstantLocations = dict[tuple[str, str], list[tuple[str, int]]]
SmellCounts = dict[str, list[dict[str, object]]]
_VERSIONED_MIGRATION_DIRECTORY_PAIRS = frozenset(
    {
        ("alembic", "versions"),
        ("migrations", "versions"),
    }
)


def _is_literal_constant(node: ast.AST) -> bool:
    """Return whether ``node`` is composed only of literal container values."""
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, (ast.List, ast.Set, ast.Tuple)):
        return all(_is_literal_constant(item) for item in node.elts)
    if isinstance(node, ast.Dict):
        return all(
            key is not None and _is_literal_constant(key) and _is_literal_constant(value)
            for key, value in zip(node.keys, node.values)
        )
    return False



def _is_versioned_migration_path(filepath: str) -> bool:
    """Return whether a file is an immutable versioned schema migration."""
    path_parts = tuple(
        part.casefold() for part in re.split(r"[\\/]+", filepath) if part
    )
    return any(
        path_parts[index : index + 2] in _VERSIONED_MIGRATION_DIRECTORY_PAIRS
        for index in range(len(path_parts) - 1)
    )


def _is_constant_name(name: str) -> bool:
    return bool(re.match(r"^_?[A-Z][A-Z0-9_]+$", name))


def _constant_value_repr(
    node: ast.AST, filepath: str, lineno: int
) -> str | None:
    if not _is_literal_constant(node):
        return None
    try:
        value_repr = ast.dump(node)
    except (RecursionError, ValueError) as exc:
        logger.debug(
            "Skipping unserializable constant in %s:%s: %s",
            filepath,
            lineno,
            exc,
        )
        return None
    if len(value_repr) > 500:
        return None
    return value_repr


def _collect_assignment_constants(
    node: ast.Assign,
    filepath: str,
    constants_by_key: ConstantLocations,
) -> None:
    for target in node.targets:
        if not isinstance(target, ast.Name) or not _is_constant_name(target.id):
            continue
        value_repr = _constant_value_repr(node.value, filepath, node.lineno)
        if value_repr is None:
            continue
        key = (target.id, value_repr)
        constants_by_key.setdefault(key, []).append((filepath, node.lineno))


def collect_module_constants(
    filepath: str,
    content: str,
    constants_by_key: ConstantLocations,
) -> None:
    """Collect module-level constant assignments for cross-file duplicate detection.

    Only collects UPPER_CASE or _UPPER_CASE names assigned to simple literals
    (dicts, lists, sets, tuples, numbers, strings).
    """
    if _is_versioned_migration_path(filepath):
        return

    try:
        tree = parse_python_ast(content, filename=filepath)
    except SyntaxError as exc:
        logger.debug(
            "Skipping unparseable python file %s while collecting constants: %s",
            filepath,
            exc,
        )
        return

    for node in tree.body:
        if isinstance(node, ast.Assign):
            _collect_assignment_constants(node, filepath, constants_by_key)


def detect_duplicate_constants(
    constants_by_key: ConstantLocations,
    smell_counts: SmellCounts,
) -> None:
    """Flag constants defined identically in multiple files."""
    for (name, _value_repr), locations in constants_by_key.items():
        if len(locations) < 2:
            continue
        files = set(fp for fp, _ in locations)
        if len(files) < 2:
            continue
        for filepath, lineno in locations:
            other_files = [fp for fp, _ in locations if fp != filepath]
            smell_counts["duplicate_constant"].append(
                {
                    "file": filepath,
                    "line": lineno,
                    "content": f"{name} also defined in {', '.join(Path(f).name for f in other_files[:3])}",
                }
            )


def _star_import_target(
    node: ast.ImportFrom, file_dir: Path, scan_root: Path
) -> Path | None:
    if not any(alias.name == "*" for alias in node.names):
        return None
    module = node.module or ""
    return _resolve_import_target(module, node.level, file_dir, scan_root)


def _target_has_all(target: Path, filepath: str) -> bool | None:
    target_content = read_python_source(str(target))
    if target_content is None:
        logger.debug(
            "Skipping unreadable import target %s referenced by %s",
            target,
            filepath,
        )
        return None
    return bool(re.search(r"^__all__\s*=", target_content, re.MULTILINE))


def detect_star_import_no_all(
    filepath: str,
    content: str,
    scan_root: Path,
    smell_counts: SmellCounts,
) -> None:
    """Flag `from X import *` where the target module has no __all__.

    Resolves relative and absolute imports within the scan root and checks
    whether the target .py file defines __all__. Only flags targets that
    are part of the scanned project (not stdlib/third-party).
    """
    try:
        tree = parse_python_ast(content, filename=filepath)
    except SyntaxError as exc:
        logger.debug(
            "Skipping unparseable python file %s for star-import analysis: %s",
            filepath,
            exc,
        )
        return

    file_dir = Path(filepath).parent

    for node in walk_nodes(tree):
        if not isinstance(node, ast.ImportFrom):
            continue
        target = _star_import_target(node, file_dir, scan_root)
        if target is None:
            continue
        has_all = _target_has_all(target, filepath)
        if has_all is None or has_all:
            continue
        module = node.module or ""
        level = node.level
        smell_counts["star_import_no_all"].append(
            {
                "file": filepath,
                "line": node.lineno,
                "content": f"from {('.' * level) + module} import * (target has no __all__)",
            }
        )


def _relative_import_base(file_dir: Path, level: int, scan_root: Path) -> Path | None:
    base = file_dir
    for _ in range(level - 1):
        base = base.parent
    if not is_within(base.resolve(), scan_root):
        return None
    return base


def _import_candidate(
    base: Path, parts: list[str], scan_root: Path
) -> Path | None:
    target_dir = base / Path(*parts) if parts else base
    init_path = target_dir / "__init__.py"
    if init_path.is_file() and is_within(init_path.resolve(), scan_root):
        return init_path
    module_path = target_dir.with_suffix(".py")
    if module_path.is_file() and is_within(module_path.resolve(), scan_root):
        return module_path
    return None


def _resolve_import_target(
    module: str, level: int, file_dir: Path, scan_root: Path
) -> Path | None:
    """Resolve a Python import to a file path within the scan root.

    Returns the target .py file, or None if unresolvable or outside the project.
    """
    scan_root = scan_root.resolve()
    if level > 0:
        base = _relative_import_base(file_dir, level, scan_root)
        if base is None:
            return None
        bases: tuple[Path, ...] = (base,)
    else:
        bases = tuple(dict.fromkeys((scan_root, scan_root.parent)))
    parts = module.split(".") if module else []
    for base in bases:
        found = _import_candidate(base, parts, scan_root)
        if found is not None:
            return found
    return None


_VESTIGIAL_KEYWORDS = re.compile(
    r"\b(?:unused|legacy|backward|compat|deprecated|no longer|kept for)\b",
    re.IGNORECASE,
)


def detect_vestigial_parameter(
    filepath: str,
    content: str,
    lines: list[str],
    smell_counts: SmellCounts,
) -> None:
    """Flag function parameters annotated as unused/deprecated in nearby comments.

    Scans comments within the line range of each function signature for keywords
    like 'unused', 'legacy', 'deprecated', 'backward compat', etc.
    """
    try:
        tree = parse_python_ast(content, filename=filepath)
    except SyntaxError as exc:
        logger.debug(
            "Skipping unparseable python file %s for vestigial-param analysis: %s",
            filepath,
            exc,
        )
        return

    for node in walk_nodes(tree):
        if not isinstance(node, FUNCTION_NODES):
            continue
        sig_start = node.lineno - 1
        if node.body:
            sig_end = node.body[0].lineno - 1
        else:
            sig_end = sig_start + 1

        for i in range(sig_start, min(sig_end, len(lines))):
            line = lines[i]
            comment_idx = line.find("#")
            if comment_idx == -1:
                continue
            comment = line[comment_idx:]
            if _VESTIGIAL_KEYWORDS.search(comment):
                smell_counts["vestigial_parameter"].append(
                    {
                        "file": filepath,
                        "line": i + 1,
                        "content": f"{node.name}(): {comment.strip()[:80]}",
                    }
                )
                break
