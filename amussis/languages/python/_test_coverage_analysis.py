"""Pure path, AST, and ownership helpers for Python test coverage mapping.

Split out of ``test_coverage.py`` to keep its hook surface within the
grandfathered module-size ceiling. The public hooks stay in
``test_coverage.py`` so resolution, reading, and memoization keep their
module-level lookup seams.
"""

import ast
import os
from collections.abc import Callable
from pathlib import Path

from amussis.languages.python._test_coverage_paths import (
    _match_production_candidate,
    _ProductionPathIndex,
)


def _ensure_path_index(
    path_index: _ProductionPathIndex | None, production_files: set[str]
) -> _ProductionPathIndex:
    if path_index is not None:
        return path_index
    return _ProductionPathIndex(production_files)


def _resolve_python_file_spec(
    normalized_spec: str, path_index: _ProductionPathIndex
) -> str | None:
    relative_spec = normalized_spec.lstrip("./")
    exact = path_index.exact(relative_spec)
    if exact is not None:
        return exact
    if "/" in relative_spec:
        return path_index.suffix(relative_spec)
    return path_index.basename(relative_spec)


def _match_module_candidate(
    candidate: str,
    test_path: str,
    production_files: set[str],
    path_index: _ProductionPathIndex,
    prefixes: tuple[str, ...],
) -> str | None:
    matched = _match_production_candidate(candidate, path_index=path_index)
    if matched:
        return matched
    for prefix in prefixes:
        prefixed = f"{prefix}{candidate}"
        matched = _match_production_candidate(prefixed, path_index=path_index)
        if matched:
            return matched
    if test_path:
        sibling = os.path.join(os.path.dirname(test_path), candidate)
        if sibling in production_files:
            return sibling
    return None


def _resolve_module_spec(
    candidates: tuple[str, str],
    test_path: str,
    production_files: set[str],
    path_index: _ProductionPathIndex,
    prefixes: tuple[str, ...],
) -> str | None:
    for candidate in candidates:
        matched = _match_module_candidate(
            candidate, test_path, production_files, path_index, prefixes
        )
        if matched:
            return matched
    suffix_matches: set[str] = set()
    for candidate in candidates:
        suffix_matches |= path_index.suffix_matches(candidate)
    if len(suffix_matches) == 1:
        return next(iter(suffix_matches))
    return None


def _cached_barrel_reexports(
    memo: dict[object, object] | None, barrel_key: tuple[str, str]
) -> set[str] | None:
    if memo is None:
        return None
    cached = memo.get(barrel_key)
    return cached if isinstance(cached, set) else None


def _read_barrel_content(
    filepath: str,
    read_text_fn: Callable[[str], str | None] | None,
    read_source: Callable[[str], str | None],
) -> str | None:
    if read_text_fn is not None:
        return read_text_fn(filepath)
    return read_source(filepath)


def _store_barrel_memo(
    memo: dict[object, object] | None,
    barrel_key: tuple[str, str],
    results: set[str],
) -> None:
    if memo is not None:
        memo[barrel_key] = results


def _candidate_paths(dirname: str, parent: str, src: str) -> list[str]:
    candidates = [f"{dirname}/{src}" if dirname else src]
    if parent:
        candidates.append(f"{parent}/{src}")
    return candidates


def _test_source_candidates(test_path: str) -> list[str]:
    dirname, _, basename = test_path.rpartition("/")
    parent = dirname.rpartition("/")[0]
    candidates: list[str] = []
    if basename.startswith("test_"):
        candidates.extend(_candidate_paths(dirname, parent, basename[5:]))
    if basename.endswith("_test.py"):
        candidates.extend(_candidate_paths(dirname, parent, basename[:-8] + ".py"))
    return candidates


def _py_comment_start(line: str) -> int | None:
    in_str: str | None = None
    for index, char in enumerate(line):
        if in_str:
            if char == "\\" and index + 1 < len(line):
                continue
            if char == in_str:
                in_str = None
        elif char in ('"', "'"):
            in_str = char
        elif char == "#":
            return index
    return None


def _record_assignment(
    assignments: dict[str, list[ast.expr]],
    target: ast.AST,
    value: ast.expr,
) -> None:
    if isinstance(target, ast.Name):
        assignments.setdefault(target.id, []).append(value)


def _path_literal_parts(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return _path_literal_parts(node.left) + _path_literal_parts(node.right)
    return []


def _record_script_spec(node: ast.AST, specs: set[str]) -> None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        if node.value.endswith(".py"):
            specs.add(node.value)
    elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        parts = _path_literal_parts(node)
        if parts and parts[-1].endswith(".py"):
            specs.add("/".join(parts))


def _read_owner_source(
    owner: str,
    read_text_fn: Callable[[str], str | None] | None,
    read_source: Callable[[str], str | None],
) -> str | None:
    if read_text_fn is not None:
        try:
            return read_text_fn(owner)
        except OSError:
            return None
    return read_source(owner)


def _owner_covers(owner_path: Path, resolved_path: Path) -> bool:
    if owner_path.name == "__init__.py":
        return owner_path.parent in resolved_path.parents
    return (
        resolved_path.parent == owner_path.parent
        and resolved_path.name.startswith(f"{owner_path.stem}_")
    )


def _promotable_owner_target(
    resolved: str | None,
    owner_path: Path,
    transitively_tested: set[str],
    promoted: set[str],
) -> str | None:
    if resolved is None or resolved not in transitively_tested:
        return None
    if resolved in promoted:
        return None
    resolved_path = Path(resolved.replace(os.sep, "/"))
    if not _owner_covers(owner_path, resolved_path):
        return None
    return resolved
