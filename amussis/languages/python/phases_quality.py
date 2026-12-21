"""Quality-focused Python detector phase runners."""

from __future__ import annotations

from pathlib import Path

from amussis.base.discovery.paths import get_project_root
from amussis.base.discovery.source import find_py_files
from amussis.base.output.terminal import log
from amussis.engine.contracts.issues import make_issue
from amussis.engine.contracts.zones import adjust_potential, filter_entries
from amussis.languages._framework.issue_factories import make_smell_issues
from amussis.languages._framework.base.shared_phases_cache import (
    _detector_tool_key,
    _file_fingerprint,
    _load_cached_smell_entries,
    _smells_cache,
    _store_cached_smell_entries,
)
from amussis.languages._framework.base.shared_phases_helpers import (
    _record_detector_coverage,
)
from amussis.languages._framework.base.types import LangRuntimeContract
from amussis.languages.python._source_cache import source_cache_scope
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
    detect_with_ruff_smells_result,
)
from amussis.engine.contracts.issues import Issue


def _smell_fingerprint_files(files: list[str], path: Path) -> list[str]:
    """Keep project-relative discovery keys and add direct star-import targets."""
    resolved = set(files)
    resolved.update(smells_detector_mod.collect_star_import_targets(files, path))
    return sorted(resolved)


def phase_smells(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], dict[str, int]]:
    """Run file/code smell detectors plus cross-file signature variance.

    The supplemental ruff rules are optional. A refusal is recorded as reduced
    ``smells`` coverage -- never read as a clean tree -- while the custom
    detectors' findings and potential are kept, because those detectors did
    run. Only a report that exists contributes ruff entries.
    """
    lang_name = str(getattr(lang, "name", ""))
    review_cache = getattr(lang, "review_cache", None)
    cache = _smells_cache(review_cache, lang_name)
    discovered = find_py_files(path)
    fingerprint = _file_fingerprint(
        scan_root=get_project_root(),
        files=_smell_fingerprint_files(discovered, path),
        zone_map=getattr(lang, "zone_map", None),
        include_zone=True,
        salt=f"smells:{lang_name}:{_detector_tool_key(lang, (), path)}",
    )
    cached = (
        _load_cached_smell_entries(cache, fingerprint=fingerprint)
        if isinstance(cache, dict)
        else None
    )
    if cached is not None:
        entries, total_files = cached
    else:
        entries, total_files = smells_detector_mod.detect_smells(path)
        if isinstance(cache, dict):
            _store_cached_smell_entries(
                cache,
                fingerprint=fingerprint,
                entries=entries,
                total_files=total_files,
            )
    ruff_run = detect_with_ruff_smells_result(path)
    _record_detector_coverage(lang, ruff_run.coverage())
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
    deliberately not a new failure mode, so the exit code is unchanged. The
    shared recorder owns merging and warning publication, so repeated losses
    for ``layer_violation`` stay one canonical record.
    """
    _record_detector_coverage(lang, status.coverage())

def phase_layer_violation(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], dict[str, int]]:
    """Find package/layer boundary violations via import-linter.

    Only a completed run may report zero violations. A missing tool, a timeout,
    an execution failure or unparseable output is recorded as reduced detector
    coverage, so an empty result is never mistaken for a clean architecture.
    """
    run = import_linter_adapter_mod.detect_with_import_linter_result(path)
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
    return results, {"layer_violation": adjust_potential(lang.zone_map, total_files)}


def phase_dict_keys(path: Path, lang: LangRuntimeContract) -> tuple[list[Issue], dict[str, int]]:
    """Run dict-key flow and schema-drift analysis."""
    with source_cache_scope(path):
        return _phase_dict_keys(path, lang)


def _phase_dict_keys(
    path: Path, lang: LangRuntimeContract
) -> tuple[list[Issue], dict[str, int]]:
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
                else f"{entry['kind']}::{entry['key']}",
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
                f"schema_drift::{entry['key']}",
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
                f"schema_drift::{entry['key']}",
                tier=entry["tier"],
                confidence=entry["confidence"],
                summary=entry["summary"],
                detail={"line": entry["line"]},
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
