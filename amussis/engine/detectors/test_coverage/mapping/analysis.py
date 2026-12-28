"""Analysis helpers extracted from coverage mapping orchestration."""

from __future__ import annotations

import logging
import os
import re
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

OVER_MOCKED_SURPLUS_PER_TEST = 10
"""Mocks per test function above which a file is over-mocked regardless of assertion padding."""

_NEVER_MATCHING_RE = re.compile(r"(?!)")
"""Fallback for a language module without ``TEST_FUNCTION_RE``: matches nothing."""


def _identity_strip_comments(text: str) -> str:
    """Fallback for a language module without a ``strip_comments`` hook."""
    return text


def _never_placeholder(_content: str, **_hooks: object) -> bool:
    """Fallback for a language module without an ``is_placeholder_test`` hook."""
    return False


def transitive_coverage(
    directly_tested: set[str],
    graph: dict,
    production_files: set[str],
) -> set[str]:
    """BFS from directly-tested files through dep-graph imports."""
    visited = set(directly_tested)
    queue = deque(directly_tested)

    while queue:
        current = queue.popleft()
        entry = graph.get(current)
        if entry is None:
            continue
        for imported in entry.get("imports", set()):
            if imported in production_files and imported not in visited:
                visited.add(imported)
                queue.append(imported)

    return visited - directly_tested


def _pattern_list(mod: object, attr: str) -> list:
    return list(getattr(mod, attr, None) or [])


def _quality_lang_hooks(
    load_lang_module: Callable[[str], object], lang_name: str
) -> tuple[list, list, list, Any, Callable[..., str], Callable[..., bool]]:
    mod = load_lang_module(lang_name)
    assert_pats = _pattern_list(mod, "ASSERT_PATTERNS")
    mock_pats = _pattern_list(mod, "MOCK_PATTERNS")
    snapshot_pats = _pattern_list(mod, "SNAPSHOT_PATTERNS")
    test_func_re = getattr(mod, "TEST_FUNCTION_RE", None)
    if test_func_re is None or not hasattr(test_func_re, "findall"):
        test_func_re = _NEVER_MATCHING_RE
    strip_comments = getattr(mod, "strip_comments", None)
    if not callable(strip_comments):
        strip_comments = _identity_strip_comments
    placeholder_classifier = getattr(mod, "is_placeholder_test", None)
    if not callable(placeholder_classifier):
        placeholder_classifier = _never_placeholder
    return (
        assert_pats,
        mock_pats,
        snapshot_pats,
        test_func_re,
        strip_comments,
        placeholder_classifier,
    )


@dataclass(frozen=True)
class _TestFileStats:
    stripped: str
    assertions: int
    mocks: int
    snapshots: int
    test_functions: int


def _count_pattern_lines(lines: list[str], patterns: list) -> int:
    return sum(
        1 for line in lines if any(pat.search(line) for pat in patterns)
    )


def _classify_placeholder(
    placeholder_classifier: Callable[..., bool],
    stats: _TestFileStats,
    test_path: str,
    logger: logging.Logger,
) -> bool:
    try:
        return bool(
            placeholder_classifier(
                stats.stripped,
                assertions=stats.assertions,
                test_functions=stats.test_functions,
            )
        )
    except TypeError as exc:
        logger.debug(
            "Best-effort fallback failed while trying to classify placeholder "
            "test quality for %s: %s",
            test_path,
            exc,
        )
        return False


def _is_over_mocked(mocks: int, assertions: int, test_functions: int) -> bool:
    return (
        mocks > assertions * 2 and assertions < test_functions * 3
    ) or mocks > OVER_MOCKED_SURPLUS_PER_TEST * test_functions


def _classify_test_quality(stats: _TestFileStats, is_placeholder: bool) -> str:
    if stats.test_functions == 0:
        return "no_tests"
    if stats.assertions == 0:
        return "assertion_free"
    if is_placeholder:
        return "placeholder_smoke"
    if _is_over_mocked(stats.mocks, stats.assertions, stats.test_functions):
        return "over_mocked"
    if stats.snapshots > 0 and stats.snapshots > stats.assertions * 0.5:
        return "snapshot_heavy"
    assertions_per_test = stats.assertions / stats.test_functions
    if assertions_per_test < 1:
        return "smoke"
    if assertions_per_test >= 3:
        return "thorough"
    return "adequate"


def _analyze_test_file(
    test_path: str,
    hooks: tuple[list, list, list, Any, Callable[..., str], Callable[..., bool]],
    read_coverage_file_fn: Callable[..., Any],
    logger: logging.Logger,
) -> dict | None:
    (
        assert_pats,
        mock_pats,
        snapshot_pats,
        test_func_re,
        strip_comments,
        placeholder_classifier,
    ) = hooks
    read_result = read_coverage_file_fn(
        test_path,
        context="coverage_quality_analysis",
    )
    if not read_result.ok:
        return None
    stripped = strip_comments(read_result.content)
    lines = stripped.splitlines()
    stats = _TestFileStats(
        stripped=stripped,
        assertions=_count_pattern_lines(lines, assert_pats),
        mocks=_count_pattern_lines(lines, mock_pats),
        snapshots=_count_pattern_lines(lines, snapshot_pats),
        test_functions=len(test_func_re.findall(stripped)),
    )
    is_placeholder = _classify_placeholder(
        placeholder_classifier,
        stats,
        test_path,
        logger,
    )
    quality = _classify_test_quality(stats, is_placeholder)
    return {
        "assertions": stats.assertions,
        "mocks": stats.mocks,
        "test_functions": stats.test_functions,
        "snapshots": stats.snapshots,
        "placeholder": is_placeholder,
        "quality": quality,
    }


def analyze_test_quality(
    test_files: set[str],
    lang_name: str,
    *,
    load_lang_module: Callable[[str], object],
    read_coverage_file_fn: Callable[..., Any],
    logger: logging.Logger,
) -> dict[str, dict]:
    """Analyze test quality per file using language-specific heuristics."""
    hooks = _quality_lang_hooks(load_lang_module, lang_name)
    quality_map: dict[str, dict] = {}
    for test_path in test_files:
        entry = _analyze_test_file(
            test_path, hooks, read_coverage_file_fn, logger
        )
        if entry is not None:
            quality_map[test_path] = entry
    return quality_map


def _build_prod_by_module(
    production_files: set[str],
    *,
    project_root: str,
) -> dict[str, str]:
    """Build module lookup map for production files."""
    root_str = project_root + os.sep
    prod_by_module: dict[str, str] = {}
    ambiguous_aliases: set[str] = set()

    def assign_alias(alias: str, prod_file: str) -> None:
        if not alias or alias in ambiguous_aliases:
            return
        existing = prod_by_module.get(alias)
        if existing is None or existing == prod_file:
            prod_by_module[alias] = prod_file
            return
        ambiguous_aliases.add(alias)
        prod_by_module.pop(alias, None)

    for prod_file in production_files:
        rel_path = (
            prod_file[len(root_str) :]
            if prod_file.startswith(root_str)
            else prod_file
        )
        if rel_path.startswith("src/") or rel_path.startswith("src\\"):
            rel_path = rel_path[4:]
        module_name = rel_path.replace("/", ".").replace("\\", ".")
        if "." in module_name:
            module_name = module_name.rsplit(".", 1)[0]
        assign_alias(module_name, prod_file)
        if module_name.endswith(".__init__"):
            assign_alias(module_name[: -len(".__init__")], prod_file)
        parts = module_name.split(".")
        if parts:
            assign_alias(parts[-1], prod_file)
    return prod_by_module


def _prod_module_name(prod_file: str, project_root: str) -> str:
    root_str = project_root + os.sep
    rel_prod = prod_file[len(root_str):] if prod_file.startswith(root_str) else prod_file
    module_name = rel_prod.replace("/", ".").replace("\\", ".")
    if "." in module_name:
        module_name = module_name.rsplit(".", 1)[0]
    return module_name


def _prod_module_map(prod_file: str, project_root: str) -> dict[str, str]:
    module_name = _prod_module_name(prod_file, project_root)
    prod_by_module: dict[str, str] = {module_name: prod_file}
    parts = module_name.split(".")
    if parts:
        prod_by_module[parts[-1]] = prod_file
    return prod_by_module


def _test_covers_prod(
    test_path: str,
    prod_file: str,
    graph: dict,
    parsed_imports_by_test: dict[str, set[str]],
    prod_by_module: dict[str, str],
    lang_name: str,
    parse_test_imports_fn: Callable[[str, set[str], dict[str, str], str], set[str]],
    map_test_to_source_fn: Callable[[str, set[str], str], str | None],
    map_test_to_sources_fn: Callable[[str, set[str], str], set[str]] | None,
) -> bool:
    entry = graph.get(test_path)
    if entry and prod_file in entry.get("imports", set()):
        return True
    parsed = parsed_imports_by_test.get(test_path)
    if parsed is None:
        parsed = parse_test_imports_fn(
            test_path,
            {prod_file},
            prod_by_module,
            lang_name,
        )
    if prod_file in parsed:
        return True
    if map_test_to_source_fn(test_path, {prod_file}, lang_name) == prod_file:
        return True
    if map_test_to_sources_fn is None:
        return False
    return prod_file in map_test_to_sources_fn(
        test_path, {prod_file}, lang_name
    )


def get_test_files_for_prod(
    prod_file: str,
    test_files: set[str],
    graph: dict,
    lang_name: str,
    parsed_imports_by_test: dict[str, set[str]] | None,
    *,
    parse_test_imports_fn: Callable[[str, set[str], dict[str, str], str], set[str]],
    map_test_to_source_fn: Callable[[str, set[str], str], str | None],
    map_test_to_sources_fn: Callable[[str, set[str], str], set[str]] | None = None,
    project_root: str,
) -> list[str]:
    """Find which test files exercise a given production file."""
    parsed_imports_by_test = parsed_imports_by_test or {}
    prod_by_module = _prod_module_map(prod_file, project_root)
    result: list[str] = []
    for test_path in test_files:
        if _test_covers_prod(
            test_path,
            prod_file,
            graph,
            parsed_imports_by_test,
            prod_by_module,
            lang_name,
            parse_test_imports_fn,
            map_test_to_source_fn,
            map_test_to_sources_fn,
        ):
            result.append(test_path)
    return result


def build_test_import_index(
    test_files: set[str],
    production_files: set[str],
    lang_name: str,
    *,
    parse_test_imports_fn: Callable[[str, set[str], dict[str, str], str], set[str]],
    project_root: str,
) -> dict[str, set[str]]:
    """Parse test import sources once, producing a test->production import index."""
    prod_by_module = _build_prod_by_module(
        production_files,
        project_root=project_root,
    )
    index: dict[str, set[str]] = {}
    for test_path in test_files:
        index[test_path] = parse_test_imports_fn(
            test_path,
            production_files,
            prod_by_module,
            lang_name,
        )
    return index


def build_production_test_index(
    test_files: set[str],
    production_files: set[str],
    graph: dict,
    lang_name: str,
    parsed_imports_by_test: dict[str, set[str]],
    *,
    map_test_to_source_fn: Callable[[str, set[str], str], str | None],
) -> dict[str, list[str]]:
    """Build production-file -> direct-test mapping in one pass over tests."""
    related: dict[str, list[str]] = {}
    for test_path in sorted(test_files):
        covered = set(parsed_imports_by_test.get(test_path, set()))
        entry = graph.get(test_path)
        if entry:
            covered.update(
                imported
                for imported in entry.get("imports", set())
                if imported in production_files
            )
        named_source = map_test_to_source_fn(
            test_path,
            production_files,
            lang_name,
        )
        if named_source is not None:
            covered.add(named_source)
        for production_file in covered:
            related.setdefault(production_file, []).append(test_path)
    return related


__all__ = [
    "analyze_test_quality",
    "build_production_test_index",
    "build_test_import_index",
    "get_test_files_for_prod",
    "transitive_coverage",
]
