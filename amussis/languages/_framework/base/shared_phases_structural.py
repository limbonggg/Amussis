"""Structural/coupling phase runners shared by language runtimes."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from amussis.base.optional_deps import (
    TREESITTER_EXTRAS_HINT as _TREESITTER_EXTRAS_HINT,
)
from amussis.engine.detectors.base import ComplexitySignal
from amussis.engine.detectors.complexity import detect_complexity
from amussis.engine.detectors.flat_dirs import (
    FlatDirDetectionConfig,
    detect_flat_dirs,
    format_flat_dir_summary,
)
from amussis.engine.detectors.graph import detect_cycles
from amussis.engine.detectors.large import detect_large_files
from amussis.engine.detectors.orphaned import (
    OrphanedDetectionOptions,
    detect_orphaned_files,
)
from amussis.engine.detectors.single_use import detect_single_use_abstractions
from amussis.engine._state.filtering import make_issue
from amussis.engine.contracts.zones import adjust_potential, filter_entries
from amussis.languages._framework.base.structural import (
    add_structural_signal,
    merge_structural_signals,
)
from amussis.languages._framework.base.shared_phases_helpers import (
    _record_detector_coverage,
    _sync_coverage_warning,
)
from amussis.languages._framework.base.types import (
    DetectorCoverageStatus,
    LangRuntimeContract,
)
from amussis.languages._framework.treesitter.types import GrammarUnavailable
from amussis.languages._framework.issue_factories import (
    make_cycle_issues,
    make_orphaned_issues,
    make_single_use_issues,
)
from amussis.state_io import Issue

StructuralPhaseRunner = Callable[
    [Path, LangRuntimeContract],
    tuple[list[Issue], dict[str, int]],
]

STRUCTURAL_COVERAGE_DETECTOR = "structural"

_STRUCTURAL_LABEL = "Structural analysis"

# Distinct from the god-class record's reason (``generic_support.structural``):
# both publish ``STRUCTURAL_COVERAGE_DETECTOR``, so the merged record's reason is
# what tells the two losses apart.
_COMPLEXITY_GRAMMAR_UNAVAILABLE_REASON = "grammar_unavailable_complexity_signals"


def _record_grammar_unavailable(
    lang: LangRuntimeContract, error: GrammarUnavailable
) -> None:
    """Record a missing grammar as reduced coverage for the structural phase.

    Complexity signals that need the grammar report nothing when it is absent.
    Left alone that is a silent zero: the file looks simple because it was never
    parsed. The record names the grammar, and ``confidence`` is 0.0 because none
    of the tree-sitter signals contributed.

    ``detector`` is the registered id ``structural``, not the phase label: the
    dimension annotation in ``apply_scan_coverage_to_dimension_scores`` matches
    record keys against the scoring ``detectors`` mapping, so a label here would
    warn without marking File health as reduced. ``reason`` is what distinguishes
    this record from the sibling god-class record, which publishes the same
    detector id and merges into the same ``detector_coverage`` entry. A record
    must therefore name only the signals *it* lost: an "X findings are
    unaffected" clause is false whenever the sibling record reports X missing.
    """
    if not isinstance(getattr(lang, "detector_coverage", None), dict):
        return

    grammar = str(error.grammar)
    cause = f" ({error.cause})" if error.cause is not None else ""
    record = DetectorCoverageStatus(
        detector=STRUCTURAL_COVERAGE_DETECTOR,
        status="reduced",
        confidence=0.0,
        summary=(
            f"{_STRUCTURAL_LABEL}: tree-sitter complexity signals did not run "
            f"for the '{grammar}' grammar{cause}."
        ),
        impact=(
            "nesting, cyclomatic complexity, long-function, parameter and "
            "callback-depth signals are missing for this scan, so a file that "
            "looks simple may simply not have been measured on them."
        ),
        remediation=(
            f"Install a tree-sitter build that ships the {grammar} grammar "
            f"({_TREESITTER_EXTRAS_HINT}) and rerun scan."
        ),
        reason=_COMPLEXITY_GRAMMAR_UNAVAILABLE_REASON,
    )
    _record_detector_coverage(lang, record)
    _sync_coverage_warning(lang, STRUCTURAL_COVERAGE_DETECTOR)

def _detect_complexity_with_coverage(
    path: Path,
    lang: LangRuntimeContract,
    complexity_signals: list[ComplexitySignal],
    min_loc: int,
) -> tuple[list[dict], int]:
    """Run complexity detection with grammar failures routed to coverage.

    ``detect_complexity`` already degrades a missing grammar itself (it drops the
    affected signal and keeps the others), so the ``try`` here is defence in
    depth for a raise site added later -- correctness does not depend on this
    wrapper, which is why the detector is patched too.
    """
    recorded: set[str] = set()

    def record(error: GrammarUnavailable) -> None:
        if error.grammar in recorded:
            return
        recorded.add(error.grammar)
        _record_grammar_unavailable(lang, error)

    try:
        return detect_complexity(
            path,
            signals=complexity_signals,
            file_finder=lang.file_finder,
            threshold=lang.complexity_threshold,
            min_loc=min_loc,
            on_grammar_unavailable=record,
        )
    except GrammarUnavailable as error:
        record(error)
        return [], 0


def run_structural_phase(
    path: Path,
    lang: LangRuntimeContract,
    *,
    complexity_signals: list[ComplexitySignal],
    log_fn,
    min_loc: int = 40,
    god_rules=None,
    god_extractor_fn=None,
) -> tuple[list[Issue], dict[str, int]]:
    """Run large/complexity/flat-directory detectors for a language."""
    structural: dict[str, dict[str, Any]] = {}

    large_entries, file_count = detect_large_files(
        path,
        file_finder=lang.file_finder,
        threshold=lang.large_threshold,
    )
    for entry in large_entries:
        add_structural_signal(
            structural,
            entry["file"],
            f"large ({entry['loc']} LOC)",
            {"loc": entry["loc"]},
        )

    complexity_entries, _ = _detect_complexity_with_coverage(
        path, lang, complexity_signals, min_loc
    )
    for entry in complexity_entries:
        add_structural_signal(
            structural,
            entry["file"],
            f"complexity score {entry['score']}",
            {
                "complexity_score": entry["score"],
                "complexity_signals": entry["signals"],
            },
        )
        lang.complexity_map[entry["file"]] = entry["score"]

    if god_rules and god_extractor_fn:
        from amussis.engine.detectors.gods import detect_gods

        god_entries, _ = detect_gods(god_extractor_fn(path), god_rules, min_reasons=2)
        for entry in god_entries:
            add_structural_signal(
                structural,
                entry["file"],
                entry["signal_text"],
                entry["detail"],
            )
        if god_entries:
            log_fn(f"         god classes: {len(god_entries)}")

    results = merge_structural_signals(structural, log_fn)
    flat_entries, analyzed_dir_count = detect_flat_dirs(
        path,
        file_finder=lang.file_finder,
        config=FlatDirDetectionConfig(),
    )
    for entry in flat_entries:
        child_dir_count = int(entry.get("child_dir_count", 0))
        combined_score = int(entry.get("combined_score", entry.get("file_count", 0)))
        results.append(
            make_issue(
                "flat_dirs",
                entry["directory"],
                "",
                tier=3,
                confidence="medium",
                summary=format_flat_dir_summary(entry),
                detail={
                    "file_count": entry["file_count"],
                    "child_dir_count": child_dir_count,
                    "combined_score": combined_score,
                    "kind": entry.get("kind", "overload"),
                    "parent_sibling_count": int(entry.get("parent_sibling_count", 0)),
                    "wrapper_item_count": int(entry.get("wrapper_item_count", 0)),
                    "sparse_child_count": int(entry.get("sparse_child_count", 0)),
                    "sparse_child_ratio": float(entry.get("sparse_child_ratio", 0.0)),
                    "sparse_child_file_threshold": int(
                        entry.get("sparse_child_file_threshold", 0)
                    ),
                },
            )
        )
    if flat_entries:
        log_fn(
            f"         flat dirs: {len(flat_entries)} overloaded directories "
            "(files/subdirs/combined)"
        )

    potentials = {
        "structural": adjust_potential(lang.zone_map, file_count),
        "flat_dirs": analyzed_dir_count,
    }
    return results, potentials


def run_coupling_phase(
    path: Path,
    lang: LangRuntimeContract,
    *,
    build_dep_graph_fn,
    log_fn,
    post_process_fn=None,
    dynamic_import_finder=None,
) -> tuple[list[Issue], dict[str, int]]:
    """Run single-use/cycles/orphaned detectors against a language dep graph."""
    graph = build_dep_graph_fn(path)
    lang.dep_graph = graph
    zone_map = lang.zone_map
    results: list[Issue] = []

    single_entries, single_candidates = detect_single_use_abstractions(
        path,
        graph,
        barrel_names=lang.barrel_names,
    )
    single_entries = filter_entries(zone_map, single_entries, "single_use")
    single_issues = make_single_use_issues(single_entries, lang.get_area, stderr_fn=log_fn)
    if post_process_fn:
        post_process_fn(single_issues, single_entries, lang)
    results.extend(single_issues)

    cycle_entries, _ = detect_cycles(graph)
    cycle_entries = filter_entries(zone_map, cycle_entries, "cycles", file_key="files")
    results.extend(make_cycle_issues(cycle_entries, log_fn))

    orphan_entries, total_graph_files = detect_orphaned_files(
        path,
        graph,
        extensions=lang.extensions,
        options=OrphanedDetectionOptions(
            extra_entry_patterns=lang.entry_patterns,
            extra_barrel_names=lang.barrel_names,
            dynamic_import_finder=dynamic_import_finder,
        ),
    )
    orphan_entries = filter_entries(zone_map, orphan_entries, "orphaned")
    orphan_issues = make_orphaned_issues(orphan_entries, log_fn)
    if post_process_fn:
        post_process_fn(orphan_issues, orphan_entries, lang)
    results.extend(orphan_issues)

    log_fn(f"         -> {len(results)} coupling/structural issues total")
    potentials = {
        "single_use": adjust_potential(zone_map, single_candidates),
        "cycles": adjust_potential(zone_map, total_graph_files),
        "orphaned": adjust_potential(zone_map, total_graph_files),
    }
    return results, potentials


def make_structural_coupling_phase_pair(
    *,
    complexity_signals: list[ComplexitySignal],
    build_dep_graph_fn,
    log_fn,
) -> tuple[StructuralPhaseRunner, StructuralPhaseRunner]:
    """Create default structural/coupling phase callables for a language."""

    def phase_structural(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], dict[str, int]]:
        return run_structural_phase(
            path,
            lang,
            complexity_signals=complexity_signals,
            log_fn=log_fn,
        )

    def phase_coupling(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], dict[str, int]]:
        return run_coupling_phase(
            path,
            lang,
            build_dep_graph_fn=build_dep_graph_fn,
            log_fn=log_fn,
        )

    return phase_structural, phase_coupling


__all__ = [
    "make_structural_coupling_phase_pair",
    "run_coupling_phase",
    "run_structural_phase",
]
