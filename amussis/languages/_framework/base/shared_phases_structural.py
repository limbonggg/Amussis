"""Structural/coupling phase runners shared by language runtimes."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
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
)
from amussis.engine.detectors.graph import detect_cycles
from amussis.engine.detectors.large import detect_large_files
from amussis.engine.detectors.orphaned import (
    OrphanedDetectionOptions,
    detect_orphaned_files,
)
from amussis.engine.detectors.satd import detect_satd
from amussis.engine.detectors.single_use import detect_single_use_abstractions
from amussis.engine.contracts.zones import adjust_potential, filter_entries
from amussis.languages._framework.base.structural import (
    add_structural_signal,
    merge_structural_signals,
)
from amussis.languages._framework.base.shared_phases_helpers import (
    _record_detector_coverage,
)
from amussis.languages._framework.base.types import (
    DetectorCoverageStatus,
    LangRuntimeContract,
)
from amussis.languages._framework.treesitter.types import GrammarUnavailable
from amussis.languages._framework.issue_factories import (
    make_cycle_issues,
    make_flat_dir_issues,
    make_orphaned_issues,
    make_satd_issues,
    make_single_use_issues,
)
from amussis.engine.contracts.issues import Issue

StructuralPhaseRunner = Callable[
    [Path, LangRuntimeContract],
    tuple[list[Issue], dict[str, int]],
]

STRUCTURAL_COVERAGE_DETECTOR = "structural"

_STRUCTURAL_LABEL = "Structural analysis"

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


def _record_large_signals(structural: dict, large_entries: list[dict]) -> None:
    for entry in large_entries:
        add_structural_signal(
            structural,
            entry["file"],
            f"large ({entry['loc']} LOC)",
            {"loc": entry["loc"]},
        )


def _record_complexity_signals(
    lang: LangRuntimeContract,
    structural: dict,
    entries: list[dict],
    *,
    include_measurements: bool = False,
) -> None:
    for entry in entries:
        detail = {
            "complexity_score": entry["score"],
            "complexity_signals": entry["signals"],
        }
        if include_measurements:
            detail["complexity_measurements"] = entry.get("signal_measurements", [])
        add_structural_signal(
            structural,
            entry["file"],
            f"complexity score {entry['score']}",
            detail,
        )
        lang.complexity_map[entry["file"]] = entry["score"]


def collect_base_structural_signals(
    path: Path,
    lang: LangRuntimeContract,
    structural: dict,
    complexity_signals: list[ComplexitySignal],
    *,
    min_loc: int = 50,
) -> int:
    """Record large-file and complexity signals using *lang* thresholds."""
    large_entries, file_count = detect_large_files(
        path,
        file_finder=lang.file_finder,
        threshold=lang.large_threshold,
    )
    _record_large_signals(structural, large_entries)
    complexity_entries, _ = _detect_complexity_with_coverage(
        path, lang, complexity_signals, min_loc
    )
    _record_complexity_signals(
        lang, structural, complexity_entries, include_measurements=True
    )
    return file_count


def collect_flat_dir_signals(
    path: Path,
    lang: LangRuntimeContract,
    log_fn,
    detect_flat_dirs_fn=None,
) -> tuple[list[Issue], int]:
    detect = detect_flat_dirs_fn or detect_flat_dirs
    flat_entries, analyzed_dir_count = detect(
        path,
        file_finder=lang.file_finder,
        config=FlatDirDetectionConfig(),
    )
    return make_flat_dir_issues(flat_entries, log_fn), analyzed_dir_count


def collect_satd_signals(
    path: Path,
    lang: LangRuntimeContract,
    log_fn,
    detect_satd_fn=None,
) -> tuple[list[Issue], int]:
    finder: Callable[[Path], list[str]] = (
        lang.file_finder if lang.file_finder is not None else (lambda _p: [])
    )
    satd_entries, satd_examined = (detect_satd_fn or detect_satd)(path, finder)
    satd_entries = filter_entries(lang.zone_map, satd_entries, "satd")
    return make_satd_issues(satd_entries, log_fn), satd_examined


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
    """Run large/complexity/flat-directory/SATD detectors for a language."""
    structural: dict[str, dict[str, Any]] = {}

    large_entries, file_count = detect_large_files(
        path,
        file_finder=lang.file_finder,
        threshold=lang.large_threshold,
    )
    _record_large_signals(structural, large_entries)

    complexity_entries, _ = _detect_complexity_with_coverage(
        path, lang, complexity_signals, min_loc
    )
    _record_complexity_signals(
        lang, structural, complexity_entries, include_measurements=True
    )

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
    flat_issues, analyzed_dir_count = collect_flat_dir_signals(path, lang, log_fn)
    results.extend(flat_issues)
    satd_issues, satd_examined = collect_satd_signals(path, lang, log_fn)
    results.extend(satd_issues)

    potentials = {
        "structural": adjust_potential(lang.zone_map, file_count),
        "flat_dirs": analyzed_dir_count,
        "satd": adjust_potential(lang.zone_map, satd_examined),
    }
    return results, potentials


@dataclass(frozen=True)
class CouplingScan:
    """Inputs and per-language seams shared by coupling detector helpers."""

    path: Path
    graph: dict
    lang: LangRuntimeContract
    log_fn: Callable[..., Any]
    post_process_fn: Callable[..., Any] | None = None
    dynamic_import_finder: Callable[..., Any] | None = None
    skip_dir_names: set[str] | None = None


def collect_single_use_coupling(scan: CouplingScan) -> tuple[list[Issue], int]:
    single_entries, single_candidates = detect_single_use_abstractions(
        scan.path,
        scan.graph,
        barrel_names=scan.lang.barrel_names,
    )
    single_entries = filter_entries(
        scan.lang.zone_map, single_entries, "single_use"
    )
    single_issues = make_single_use_issues(
        single_entries,
        scan.lang.get_area,
        skip_dir_names=scan.skip_dir_names,
        stderr_fn=scan.log_fn,
    )
    if scan.post_process_fn:
        scan.post_process_fn(single_issues, single_entries, scan.lang)
    return single_issues, single_candidates


def collect_orphaned_coupling(scan: CouplingScan) -> tuple[list[Issue], int]:
    orphan_entries, total_graph_files = detect_orphaned_files(
        scan.path,
        scan.graph,
        extensions=scan.lang.extensions,
        options=OrphanedDetectionOptions(
            extra_entry_patterns=scan.lang.entry_patterns,
            extra_barrel_names=scan.lang.barrel_names,
            dynamic_import_finder=scan.dynamic_import_finder,
        ),
    )
    orphan_entries = filter_entries(scan.lang.zone_map, orphan_entries, "orphaned")
    orphan_issues = make_orphaned_issues(orphan_entries, scan.log_fn)
    if scan.post_process_fn:
        scan.post_process_fn(orphan_issues, orphan_entries, scan.lang)
    return orphan_issues, total_graph_files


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
    scan = CouplingScan(
        path,
        graph,
        lang,
        log_fn,
        post_process_fn=post_process_fn,
        dynamic_import_finder=dynamic_import_finder,
    )

    single_issues, single_candidates = collect_single_use_coupling(scan)
    results: list[Issue] = list(single_issues)

    cycle_entries, _ = detect_cycles(graph)
    cycle_entries = filter_entries(zone_map, cycle_entries, "cycles", file_key="files")
    results.extend(make_cycle_issues(cycle_entries, log_fn))

    orphan_issues, total_graph_files = collect_orphaned_coupling(scan)
    results.extend(orphan_issues)

    log_fn(f"         -> {len(results)} coupling/structural issues total")
    potentials = {
        "single_use": adjust_potential(zone_map, single_candidates),
        "cycles": adjust_potential(zone_map, total_graph_files),
        "orphaned": adjust_potential(zone_map, total_graph_files),
    }
    return results, potentials


def make_structural_phase(
    *,
    complexity_signals: list[ComplexitySignal],
    log_fn: Callable[[str], None],
) -> StructuralPhaseRunner:
    """Build a structural phase callable for one language's complexity signals."""

    def phase_structural(
        path: Path, lang: LangRuntimeContract
    ) -> tuple[list[Issue], dict[str, int]]:
        return run_structural_phase(
            path,
            lang,
            complexity_signals=complexity_signals,
            log_fn=log_fn,
        )

    return phase_structural


def make_coupling_phase(
    *,
    build_dep_graph_fn: Callable[[Path], dict[str, Any]],
    log_fn: Callable[[str], None],
    dynamic_import_finder: Callable[[Path, list[str]], set[str]] | None = None,
) -> StructuralPhaseRunner:
    """Build a coupling phase callable for one language's dependency graph."""

    def phase_coupling(
        path: Path, lang: LangRuntimeContract
    ) -> tuple[list[Issue], dict[str, int]]:
        return run_coupling_phase(
            path,
            lang,
            build_dep_graph_fn=build_dep_graph_fn,
            log_fn=log_fn,
            dynamic_import_finder=dynamic_import_finder,
        )

    return phase_coupling


def make_structural_coupling_phase_pair(
    *,
    complexity_signals: list[ComplexitySignal],
    build_dep_graph_fn,
    log_fn,
) -> tuple[StructuralPhaseRunner, StructuralPhaseRunner]:
    """Create default structural/coupling phase callables for a language."""
    return (
        make_structural_phase(
            complexity_signals=complexity_signals,
            log_fn=log_fn,
        ),
        make_coupling_phase(
            build_dep_graph_fn=build_dep_graph_fn,
            log_fn=log_fn,
        ),
    )


__all__ = [
    "CouplingScan",
    "collect_flat_dir_signals",
    "collect_orphaned_coupling",
    "collect_satd_signals",
    "collect_single_use_coupling",
    "collect_base_structural_signals",
    "make_coupling_phase",
    "make_structural_coupling_phase_pair",
    "make_structural_phase",
    "run_coupling_phase",
    "run_structural_phase",
]
