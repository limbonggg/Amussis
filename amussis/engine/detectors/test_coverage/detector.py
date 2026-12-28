"""Test coverage gap detection — static analysis of test mapping and quality."""

from __future__ import annotations

import os

from amussis.base.discovery.paths import get_project_root
from amussis.engine.contracts.zones import FileZoneMap
from amussis.engine.detectors.coverage_reports import FileCoverageMetrics

from .discovery import (
    _discover_scorable_and_tests,
    _no_tests_issues,
    _normalize_graph_paths,
)
from .heuristics import _expand_direct_test_targets, _has_inline_tests
from .io import coverage_read_scope
from .issues import (
    _generate_issues,
)
from .mapping import (
    analyze_test_quality,
    import_based_mapping,
    naming_based_mapping,
    promote_owner_coverage,
    transitive_coverage,
)
from .mapping.imports import (
    _discover_additional_test_mapping_files,
)


def _covered_files_from_report(
    production_files: set[str],
    coverage_metrics: dict[str, FileCoverageMetrics] | None,
) -> set[str]:
    """Return production files credited by measured test-coverage report data."""
    if not coverage_metrics:
        return set()
    root_prefix = str(get_project_root()) + os.sep
    covered: set[str] = set()
    for filepath in production_files:
        rel_key = (
            filepath[len(root_prefix) :]
            if filepath.startswith(root_prefix)
            else filepath
        )
        rel_key = rel_key.replace("\\", "/").removeprefix("./")
        metrics = coverage_metrics.get(rel_key)
        if metrics is not None and metrics.is_covered:
            covered.add(filepath)
    return covered


def _inline_tested_files(
    scorable: set[str],
    production_files: set[str],
    lang_name: str,
) -> set[str]:
    return {
        filepath
        for filepath in scorable
        if filepath in production_files and _has_inline_tests(filepath, lang_name)
    }


def _mapping_test_files(
    test_files: set[str],
    production_files: set[str],
    lang_name: str,
) -> set[str]:
    mapping_test_files = set(test_files)
    if test_files:
        mapping_test_files |= _discover_additional_test_mapping_files(
            test_files,
            production_files,
            lang_name,
        )
    return mapping_test_files


def _directly_tested_files(
    *,
    graph: dict,
    production_files: set[str],
    test_files: set[str],
    lang_name: str,
    inline_tested: set[str],
    report_covered: set[str],
) -> set[str]:
    mapping_test_files = _mapping_test_files(test_files, production_files, lang_name)
    directly_tested = set(inline_tested) | report_covered
    if mapping_test_files:
        directly_tested |= import_based_mapping(
            graph,
            mapping_test_files,
            production_files,
            lang_name,
        )
    if test_files:
        directly_tested |= naming_based_mapping(test_files, production_files, lang_name)
    directly_tested |= _expand_direct_test_targets(
        directly_tested,
        production_files,
        lang_name,
    )
    return directly_tested


def _coverage_entries(
    *,
    graph: dict,
    production_files: set[str],
    test_files: set[str],
    scorable: set[str],
    lang_name: str,
    complexity_map: dict[str, float] | None,
    inline_tested: set[str],
    report_covered: set[str],
) -> list[dict]:
    directly_tested = _directly_tested_files(
        graph=graph,
        production_files=production_files,
        test_files=test_files,
        lang_name=lang_name,
        inline_tested=inline_tested,
        report_covered=report_covered,
    )
    transitively_tested = transitive_coverage(directly_tested, graph, production_files)
    owner_covered = promote_owner_coverage(
        directly_tested,
        transitively_tested,
        production_files,
        lang_name,
    )
    directly_tested |= owner_covered
    transitively_tested -= owner_covered
    test_quality = analyze_test_quality(test_files, lang_name)
    return _generate_issues(
        scorable,
        directly_tested,
        transitively_tested,
        test_quality,
        graph,
        lang_name,
        complexity_map=complexity_map,
    )


def detect_test_coverage(
    graph: dict,
    zone_map: FileZoneMap,
    lang_name: str,
    extra_test_files: set[str] | None = None,
    complexity_map: dict[str, float] | None = None,
    coverage_metrics: dict[str, FileCoverageMetrics] | None = None,
) -> tuple[list[dict], int]:
    with coverage_read_scope():
        graph = _normalize_graph_paths(graph)

        production_files, test_files, scorable, potential = _discover_scorable_and_tests(
            graph=graph,
            zone_map=zone_map,
            lang_name=lang_name,
            extra_test_files=extra_test_files,
        )
        if not scorable:
            return [], 0

        inline_tested = _inline_tested_files(scorable, production_files, lang_name)
        report_covered = _covered_files_from_report(production_files, coverage_metrics)

        if not test_files and not inline_tested and not report_covered:
            entries = _no_tests_issues(scorable, graph, lang_name, complexity_map)
            return entries, potential

        entries = _coverage_entries(
            graph=graph,
            production_files=production_files,
            test_files=test_files,
            scorable=scorable,
            lang_name=lang_name,
            complexity_map=complexity_map,
            inline_tested=inline_tested,
            report_covered=report_covered,
        )
        return entries, potential
