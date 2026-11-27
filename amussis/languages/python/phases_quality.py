"""Quality-focused Python detector phase runners."""

from __future__ import annotations

from pathlib import Path

from amussis.base.output.terminal import log
from amussis.engine._state.filtering import make_issue
from amussis.engine.contracts.zones import adjust_potential, filter_entries
from amussis.languages._framework.issue_factories import make_smell_issues
from amussis.languages._framework.base.shared_phases_helpers import (
    _coverage_to_dict,
    _record_detector_coverage,
    _sync_coverage_warning,
)
from amussis.languages._framework.base.types import LangRuntimeContract
from amussis.languages.python.detectors import dict_keys as dict_keys_detector_mod
from amussis.languages.python.detectors.dict_keys.schema import (
    detect_schema_drift_with_semantic_corrections,
)
from amussis.languages.python.detectors import (
    import_linter_adapter as import_linter_adapter_mod,
)
from amussis.languages.python.detectors import (
    mutable_state_scan as mutable_state_detector_mod,
)
from amussis.languages.python.detectors import smells as smells_detector_mod
from amussis.languages.python.detectors.ruff_smells import (
    detect_with_ruff_smells_status,
)
from amussis.state_io import Issue


def phase_smells(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], dict[str, int]]:
    """Run file/code smell detectors plus cross-file signature variance.

    The supplemental ruff rules are optional. A refusal is recorded as reduced
    ``smells`` coverage -- never read as a clean tree -- while the custom
    detectors' findings and potential are kept, because those detectors did
    run. Only a report that exists contributes ruff entries.
    """
    entries, total_files = smells_detector_mod.detect_smells(path)
    # One ruff run produces both the supplemental entries and the typed
    # outcome, so the coverage record can never disagree with what was merged.
    ruff_run = detect_with_ruff_smells_status(path)
    _record_detector_coverage(lang, ruff_run.coverage())
    _sync_coverage_warning(lang, "smells")
    # Supplement with ruff B/E/W rules not covered by the regex smells above.
    if ruff_run.report.diagnostics is not None:
        entries = entries + (ruff_run.entries or [])
    results = make_smell_issues(entries, log)

    return results, {
        "smells": adjust_potential(lang.zone_map, total_files),
    }


def phase_mutable_state(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], dict[str, int]]:
    """Find global mutable config patterns."""
    entries, total_files = mutable_state_detector_mod.detect_global_mutable_config(path)
    results = []
    for entry in entries:
        results.append(
            make_issue(
                "global_mutable_config",
                entry["file"],
                entry["name"],
                tier=3,
                confidence=entry["confidence"],
                summary=entry["summary"],
                detail={
                    "mutation_count": entry["mutation_count"],
                    "mutation_lines": entry["mutation_lines"],
                },
            )
        )
    if results:
        log(f"         global mutable config: {len(results)} issues")
    return results, {
        "global_mutable_config": adjust_potential(lang.zone_map, total_files),
    }


def _record_layer_violation_coverage(
    lang: LangRuntimeContract,
    status: import_linter_adapter_mod.ImportLinterRunStatus,
) -> None:
    """Record a run that did not check the contracts as reduced coverage.

    The coverage channel is the existing visibility surface (``persist_scan_coverage``
    -> ``state["scan_coverage"]`` -> the post-scan integrity report); it is
    deliberately not a new failure mode, so the exit code is unchanged.
    """
    coverage = status.coverage()
    if coverage is None:
        return
    if isinstance(getattr(lang, "detector_coverage", None), dict):
        _record_detector_coverage(lang, coverage)
    warnings = getattr(lang, "coverage_warnings", None)
    if isinstance(warnings, list) and not any(
        isinstance(entry, dict)
        and entry.get("detector") == coverage.detector
        and entry.get("reason") == coverage.reason
        for entry in warnings
    ):
        warnings.append(_coverage_to_dict(coverage))

def phase_layer_violation(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], dict[str, int]]:
    """Find package/layer boundary violations via import-linter.

    Only a completed run may report zero violations. A missing tool, a timeout,
    an execution failure or unparseable output is recorded as reduced detector
    coverage, so an empty result is never mistaken for a clean architecture.
    """
    run = import_linter_adapter_mod.detect_with_import_linter(path)
    _record_layer_violation_coverage(lang, run.status)
    if not run.status.ran:
        return [], {}

    total_files = len(lang.file_finder(path)) if lang.file_finder else 0
    results = []
    for entry in run.entries:
        results.append(
            make_issue(
                "layer_violation",
                entry["file"],
                f"{entry['source_pkg']}::{entry['target_pkg']}",
                tier=2,
                confidence=entry["confidence"],
                summary=entry["summary"],
                detail={
                    "source_pkg": entry["source_pkg"],
                    "target_pkg": entry["target_pkg"],
                    "line": entry.get("line", 0),
                    "description": entry.get("summary", ""),
                },
            )
        )
    if results:
        log(f"         layer violations: {len(results)} issues")
    # Same denominator rule as every sibling phase: the pool is the files the
    # score covers. Returning the raw count here made one violation cost a
    # share of test/vendor/config files too, so it was cheaper than a violation
    # of any other detector in the same dimension.
    return results, {"layer_violation": adjust_potential(lang.zone_map, total_files)}


def phase_dict_keys(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], dict[str, int]]:
    """Run dict-key flow and schema-drift analysis."""
    flow_entries, files_checked = dict_keys_detector_mod.detect_dict_key_flow(path)
    flow_entries = filter_entries(lang.zone_map, flow_entries, "dict_keys")

    results = []
    for entry in flow_entries:
        results.append(
            make_issue(
                "dict_keys",
                entry["file"],
                f"{entry['kind']}::{entry['variable']}::{entry['key']}"
                if "variable" in entry
                else f"{entry['kind']}::{entry['key']}::{entry['line']}",
                tier=entry["tier"],
                confidence=entry["confidence"],
                summary=entry["summary"],
                detail={
                    "kind": entry["kind"],
                    "key": entry.get("key", ""),
                    "line": entry.get("line"),
                    "info": entry.get("detail", ""),
                },
            )
        )

    drift_entries, _, semantic_correction_entries = (
        detect_schema_drift_with_semantic_corrections(path)
    )
    drift_entries = filter_entries(lang.zone_map, drift_entries, "dict_keys")
    for entry in drift_entries:
        results.append(
            make_issue(
                "dict_keys",
                entry["file"],
                f"schema_drift::{entry['key']}::{entry['line']}",
                tier=entry["tier"],
                confidence=entry["confidence"],
                summary=entry["summary"],
                detail={
                    "kind": "schema_drift",
                    "key": entry["key"],
                    "line": entry["line"],
                    "info": entry.get("detail", ""),
                },
            )
        )

    semantic_correction_entries = filter_entries(
        lang.zone_map,
        semantic_correction_entries,
        "dict_keys",
    )
    semantic_corrections = getattr(lang, "semantic_corrections", None)
    if isinstance(semantic_corrections, dict):
        for entry in semantic_correction_entries:
            correction_issue = make_issue(
                "dict_keys",
                entry["file"],
                f"schema_drift::{entry['key']}::{entry['line']}",
                tier=entry["tier"],
                confidence=entry["confidence"],
                summary=entry["summary"],
            )
            semantic_corrections[correction_issue["id"]] = {
                "detector": "dict_keys",
                "kind": "schema_drift",
                "file": correction_issue["file"],
                "key": entry["key"],
                "line": str(entry["line"]),
                "rule": entry["rule"],
                "evidence": (
                    f"{entry['file']}:{entry['line']} is "
                    f"{entry['comparison_scope']} and is absent from "
                    "the scoped schema-drift output"
                ),
            }

    log(f"         -> {len(results)} dict key issues")
    return results, {
        "dict_keys": adjust_potential(lang.zone_map, files_checked),
    }


__all__ = [
    "phase_dict_keys",
    "phase_layer_violation",
    "phase_mutable_state",
    "phase_smells",
]
