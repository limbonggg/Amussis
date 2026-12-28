"""Extracted heavy phase implementations for Python language pipeline."""

from __future__ import annotations

from pathlib import Path

from amussis.engine.contracts.issues import Issue, make_issue
from amussis.engine.contracts.zones import adjust_potential, filter_entries
from amussis.engine.detectors import flat_dirs as flat_dirs_detector_mod
from amussis.engine.detectors import gods as gods_detector_mod
from amussis.engine.detectors import graph as graph_detector_mod
from amussis.engine.detectors import satd as satd_detector_mod
from amussis.engine.detectors.base import ComplexitySignal, GodRule
from amussis.languages._framework.base.shared_phases_structural import (
    _CouplingScan,
    _collect_flat_dir_signals,
    _collect_orphaned_coupling,
    _collect_satd_signals,
    _collect_single_use_coupling,
    collect_base_structural_signals,
)
from amussis.languages._framework.base.structural import (
    add_structural_signal,
    merge_structural_signals,
)
from amussis.languages._framework.issue_factories import (
    make_cycle_issues,
    make_facade_issues,
    make_passthrough_issues,
)
from amussis.languages._framework.runtime_support.runtime import LangRun
from amussis.languages.python._source_cache import source_cache_scope
from amussis.languages.python.detectors import (
    coupling_contracts as coupling_contracts_detector_mod,
)
from amussis.languages.python.detectors import deps as deps_detector_mod
from amussis.languages.python.detectors import facade as facade_detector_mod
from amussis.languages.python.extractors import detect_passthrough_functions
from amussis.languages.python.extractors_classes import extract_py_classes


def run_phase_structural(
    path: Path,
    lang: LangRun,
    *,
    complexity_signals: list[ComplexitySignal],
    god_rules: list[GodRule],
    log_fn,
) -> tuple[list[Issue], dict[str, int]]:
    """Merge large + complexity + god classes into structural issues."""
    structural: dict[str, dict] = {}
    file_count = collect_base_structural_signals(
        path, lang, structural, complexity_signals
    )

    god_entries, _ = gods_detector_mod.detect_gods(extract_py_classes(path), god_rules)
    for entry in god_entries:
        add_structural_signal(
            structural,
            entry["file"],
            entry["signal_text"],
            entry["detail"],
        )

    results = merge_structural_signals(structural, log_fn)
    flat_issues, dir_count = _collect_flat_dir_signals(
        path, lang, log_fn, flat_dirs_detector_mod.detect_flat_dirs
    )
    results.extend(flat_issues)

    passthrough_entries = detect_passthrough_functions(path)
    results.extend(
        make_passthrough_issues(
            passthrough_entries,
            "function",
            "total_params",
            log_fn,
        )
    )

    satd_issues, satd_examined = _collect_satd_signals(
        path, lang, log_fn, satd_detector_mod.detect_satd
    )
    results.extend(satd_issues)

    potentials = {
        "structural": adjust_potential(lang.zone_map, file_count),
        "flat_dirs": dir_count,
        "satd": adjust_potential(lang.zone_map, satd_examined),
        "props": len(passthrough_entries) if passthrough_entries else 0,
    }
    return results, potentials


def run_phase_coupling(path: Path, lang: LangRun, *, log_fn) -> tuple[list[Issue], dict[str, int]]:
    """Run coupling-related detectors and return issues/potentials."""
    with source_cache_scope(path):
        return _run_phase_coupling(path, lang, log_fn=log_fn)


def _mixin_contract_issue(entry: dict) -> Issue:
    attr_preview = ", ".join(entry["required_attrs"][:4])
    if len(entry["required_attrs"]) > 4:
        attr_preview += f", +{len(entry['required_attrs']) - 4} more"
    required_count = entry["required_count"]
    tier = 4 if required_count >= 6 else 3
    confidence = "high" if required_count >= 6 else "medium"
    return make_issue(
        "coupling",
        entry["file"],
        entry["class"],
        tier=tier,
        confidence=confidence,
        summary=(
            f"Implicit host contract: {entry['class']} depends on {required_count} "
            f"undeclared self attrs ({attr_preview})"
        ),
        detail={
            "subtype": "implicit_mixin_contract",
            "required_attrs": entry["required_attrs"],
            "required_count": required_count,
            "line": entry.get("line"),
        },
    )


def _run_phase_coupling(
    path: Path, lang: LangRun, *, log_fn
) -> tuple[list[Issue], dict[str, int]]:
    graph = deps_detector_mod.build_dep_graph(path)
    lang.dep_graph = graph
    zone_map = lang.zone_map
    scan = _CouplingScan(
        path,
        graph,
        lang,
        log_fn,
        dynamic_import_finder=deps_detector_mod.find_python_dynamic_imports,
        skip_dir_names={"commands"},
    )
    results, single_candidates = _collect_single_use_coupling(scan)

    cycle_entries, _ = graph_detector_mod.detect_cycles(graph)
    cycle_entries = filter_entries(zone_map, cycle_entries, "cycles", file_key="files")
    results.extend(make_cycle_issues(cycle_entries, log_fn))

    orphan_issues, total_graph_files = _collect_orphaned_coupling(scan)
    results.extend(orphan_issues)

    facade_entries, _ = facade_detector_mod.detect_reexport_facades(graph)
    facade_entries = filter_entries(zone_map, facade_entries, "facade")
    results.extend(make_facade_issues(facade_entries, log_fn))

    mixin_entries, coupling_candidates = (
        coupling_contracts_detector_mod.detect_implicit_mixin_contracts(path)
    )
    mixin_entries = filter_entries(zone_map, mixin_entries, "coupling")
    for entry in mixin_entries:
        results.append(_mixin_contract_issue(entry))

    log_fn(f"         -> {len(results)} coupling/structural issues total")
    potentials = {
        "single_use": adjust_potential(zone_map, single_candidates),
        "cycles": adjust_potential(zone_map, total_graph_files),
        "orphaned": adjust_potential(zone_map, total_graph_files),
        "facade": adjust_potential(zone_map, total_graph_files),
        "coupling": adjust_potential(zone_map, coupling_candidates),
    }
    return results, potentials


__all__ = ["run_phase_coupling", "run_phase_structural"]
