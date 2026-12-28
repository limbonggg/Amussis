"""Scan merge/update operations for persisted issues state."""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from typing import Any, cast

from amussis.base.registry import DETECTORS, get_detector_meta

__all__ = [
    "MergeScanOptions",
    "merge_scan",
]

from amussis.engine._scoring.attribution import (
    compute_score_attribution,
    scoring_item_snapshot,
)
from amussis.engine._state import recompute_stats
from amussis.engine._state.merge_history import _append_scan_history
from amussis.engine._state.merge_issues import (
    find_suspect_detectors,
    upsert_issues,
)
from amussis.engine._state.merge_options import MergeScanOptions
from amussis.engine._state.merge_scan_flow import (
    DetectorCoverage,
    DispositionOutcome,
    UpsertedScan,
    apply_scan_dispositions,
    derive_detector_coverage,
    finalize_merge_scan,
    prepare_merge_inputs,
    upsert_scan_issues,
)
from amussis.engine._state.schema import ensure_state_defaults
from amussis.engine.assessment_modes import TRUSTED_ASSESSMENT_MODES
from amussis.engine.contracts.issues import (
    ensure_work_item_semantics,
    utc_now,
)
from amussis.engine.contracts.state_reads import (
    last_scan_for_lang,
    scan_count_for_lang,
)
from amussis.engine.contracts.state_types import (
    ScanDiff,
    StateModel,
)


def _latest_trusted_assessment_import_timestamp(state: StateModel) -> str:
    """Return the newest trusted assessment-import timestamp, if present."""
    for raw_entry in reversed(cast(Sequence[object], state.get("assessment_import_audit", []) or [])):
        if not isinstance(raw_entry, dict):
            continue
        if raw_entry.get("mode") not in TRUSTED_ASSESSMENT_MODES:
            continue
        timestamp = str(raw_entry.get("timestamp", "")).strip()
        if timestamp:
            return timestamp
    return ""


def _find_assessment_import_entry(
    state_map: Mapping[str, Any], import_id: object
) -> dict | None:
    for entry in reversed(
        cast(Sequence[object], state_map.get("assessment_import_audit", []) or [])
    ):
        if isinstance(entry, dict) and entry.get("assessment_import_id") == import_id:
            return entry
    return None


def _import_entry_is_fresh(state_map: Mapping[str, Any], entry: dict) -> bool:
    scan_count = entry.get("reconciled_scan_count")
    return (
        entry.get("mode") in TRUSTED_ASSESSMENT_MODES
        and isinstance(scan_count, int)
        and not isinstance(scan_count, bool)
        and scan_count_for_lang(state_map) == scan_count + 1
    )


def _assessment_after_latest_import(
    payload: dict[str, Any],
    previous_last_scan: str,
    latest_trusted_import_ts: str,
) -> bool:
    if previous_last_scan == "" or latest_trusted_import_ts == "":
        return False
    if latest_trusted_import_ts <= previous_last_scan:
        return False
    assessed_at = str(payload.get("assessed_at", "")).strip()
    if assessed_at == "":
        return False
    return assessed_at >= latest_trusted_import_ts


def _preserve_fresh_assessment_on_reconcile(
    payload: dict[str, Any],
    *,
    previous_last_scan: str,
    latest_trusted_import_ts: str,
    state: StateModel | None = None,
) -> bool:
    """Suppress immediate re-staling after a fresh trusted review import.

    A scan that runs directly after a trusted review import is reconciling the
    issue inventory up to the code state that was just reviewed. If the
    assessment was imported after the previous scan, we should not immediately
    invalidate it based on that older scan delta.
    """
    state_map: Mapping[str, Any] = state if state is not None else {}
    import_id = payload.get("assessment_import_id")
    if import_id:
        entry = _find_assessment_import_entry(state_map, import_id)
        if entry is None:
            return False
        return _import_entry_is_fresh(state_map, entry)
    return _assessment_after_latest_import(
        payload, previous_last_scan, latest_trusted_import_ts
    )


def _detector_subjective_dims(detector: str) -> tuple[str, ...]:
    det_meta = get_detector_meta(detector)
    return det_meta.subjective_dimensions if det_meta else ()


def _affected_dimensions_for_detector(
    detector: str, assessments: Mapping[str, object]
) -> set[str]:
    meta = DETECTORS.get(detector)
    if meta is None or not meta.marks_dims_stale:
        return set()
    dims = _detector_subjective_dims(detector)
    if dims:
        return set(dims)
    return {
        dim
        for dim in assessments
        if isinstance(dim, str) and dim.strip()
    }


def _maybe_mark_dimension_stale(
    dimension: str,
    assessments: Mapping[str, object],
    *,
    now: str,
    previous_last_scan: str,
    latest_trusted_import_ts: str,
    state: StateModel,
) -> None:
    if dimension not in assessments:
        return
    payload = assessments[dimension]
    if not isinstance(payload, dict):
        return
    if payload.get("needs_review_refresh"):
        return
    if _preserve_fresh_assessment_on_reconcile(
        payload,
        previous_last_scan=previous_last_scan,
        latest_trusted_import_ts=latest_trusted_import_ts,
        state=state,
    ):
        return
    payload["needs_review_refresh"] = True
    payload["refresh_reason"] = "mechanical_issues_changed"
    payload["stale_since"] = now


def _mark_stale_on_mechanical_change(
    state: StateModel,
    *,
    changed_detectors: set[str],
    now: str,
    previous_last_scan: str,
) -> None:
    """Mark subjective assessments stale when mechanical issues change.

    Only marks dimensions that already have an assessment — doesn't create
    new entries for dimensions that have never been reviewed.
    """
    assessments = cast(Mapping[str, object], state.get("subjective_assessments"))
    if not isinstance(assessments, dict) or not assessments:
        return

    affected_dims: set[str] = set()
    for detector in changed_detectors:
        affected_dims.update(
            _affected_dimensions_for_detector(detector, assessments)
        )

    if not affected_dims:
        return

    latest_trusted_import_ts = _latest_trusted_assessment_import_timestamp(state)
    for dimension in sorted(affected_dims):
        _maybe_mark_dimension_stale(
            dimension,
            assessments,
            now=now,
            previous_last_scan=previous_last_scan,
            latest_trusted_import_ts=latest_trusted_import_ts,
            state=state,
        )


def _snapshot_potentials(state: StateModel) -> dict[str, Any]:
    """Copy the per-language denominator maps before the merge rewrites them.

    ``_merge_scan_inputs`` replaces ``state["potentials"][lang]`` wholesale, so
    the "before" side of the attribution diff has to be copied first. The copy
    is deep: two-slot records nest a ``scoped`` mapping, and a shallow copy
    would let a later write through the live record corrupt the
    before-attribution state.
    """
    raw = state.get("potentials")
    if not isinstance(raw, dict):
        return {}
    return {
        str(lang): copy.deepcopy(payload)
        for lang, payload in raw.items()
        if isinstance(payload, dict)
    }


def _normalize_current_issues(state: StateModel, current_issues: list[dict]) -> None:
    ensure_state_defaults(state)
    for issue in current_issues:
        if isinstance(issue, dict):
            ensure_work_item_semantics(issue)


def _scan_snapshots(
    state: StateModel, options: MergeScanOptions
) -> tuple[dict[str, Any], dict[str, Any], Any, Any]:
    # Attribution explains the headline delta, and the headline scores the
    # full known-open inventory -- so both snapshots read the full inventory,
    # not each scan's scope. Scoped snapshots would attribute a narrowed
    # re-scan's scope change as if carried debt had been fixed.
    previous_items = (
        scoring_item_snapshot(state["work_items"]) if options.record_scan else {}
    )
    # Snapshot unconditionally: the suspect guard also needs the previous
    # scan's detector inventory (see the ran-detector derivation below).
    previous_potentials = _snapshot_potentials(state)
    previous_dimension_scores = (
        copy.deepcopy(state.get("dimension_scores")) if options.record_scan else None
    )
    previous_score = (
        state.get("objective_score") if options.record_scan else None
    )
    return (
        previous_items,
        previous_potentials,
        previous_dimension_scores,
        previous_score,
    )


def _merge_scan_inputs(
    state: StateModel,
    current_issues: list[dict],
    options: MergeScanOptions,
    *,
    now: str,
    previous_potentials: dict[str, Any],
) -> tuple[UpsertedScan, DetectorCoverage, DispositionOutcome]:
    prepare_merge_inputs(state, options, now=now)
    upserted = upsert_scan_issues(state, current_issues, options, now=now)
    coverage = derive_detector_coverage(
        state,
        options,
        existing=upserted.existing,
        current_by_detector=upserted.current_by_detector,
        previous_potentials=previous_potentials,
    )
    dispositions = apply_scan_dispositions(
        options,
        coverage,
        existing=upserted.existing,
        current_ids=upserted.current_ids,
        now=now,
    )
    return upserted, coverage, dispositions


def _scan_score_attribution(
    state: StateModel,
    *,
    previous_last_scan: str,
    previous_items: dict[str, Any],
    previous_potentials: dict[str, Any],
    previous_dimension_scores: Any,
    previous_score: Any,
    current_dimension_scores: Any,
    current_score: Any,
) -> Any:
    if not previous_last_scan:
        return None
    return compute_score_attribution(
        previous_items,
        scoring_item_snapshot(state["work_items"]),
        previous_potentials,
        _snapshot_potentials(state),
        mode="lenient",
        previous_score=previous_score,
        current_score=current_score,
        previous_dimension_scores=previous_dimension_scores,
        current_dimension_scores=current_dimension_scores,
    ).to_payload()


def _record_scan_history(
    state: StateModel,
    options: MergeScanOptions,
    *,
    now: str,
    previous_last_scan: str,
    previous_snapshots: tuple[dict[str, Any], dict[str, Any], Any, Any],
    upserted: UpsertedScan,
    dispositions: DispositionOutcome,
) -> None:
    if not options.record_scan:
        return
    previous_items, previous_potentials, previous_dimension_scores, previous_score = (
        previous_snapshots
    )
    current_dimension_scores = copy.deepcopy(state.get("dimension_scores"))
    current_score = state.get("objective_score")
    score_attribution = _scan_score_attribution(
        state,
        previous_last_scan=previous_last_scan,
        previous_items=previous_items,
        previous_potentials=previous_potentials,
        previous_dimension_scores=previous_dimension_scores,
        previous_score=previous_score,
        current_dimension_scores=current_dimension_scores,
        current_score=current_score,
    )
    _append_scan_history(
        state,
        now=now,
        lang=options.lang,
        new_count=upserted.new_count,
        auto_resolved=dispositions.auto_resolved,
        ignored_count=upserted.ignored_count,
        raw_issues=upserted.raw_issues,
        suppressed_pct=upserted.suppressed_pct,
        ignore_pattern_count=len(upserted.ignore_patterns),
        score_attribution=score_attribution,
    )


def merge_scan(
    state: StateModel,
    current_issues: list[dict],
    options: MergeScanOptions | None = None,
) -> ScanDiff:
    """Merge a fresh scan into existing state and return a diff summary."""
    _normalize_current_issues(state, current_issues)
    resolved_options = options or MergeScanOptions()

    previous_last_scan = last_scan_for_lang(state, resolved_options.lang)
    previous_snapshots = _scan_snapshots(state, resolved_options)
    previous_potentials = previous_snapshots[1]
    now = utc_now()

    upserted, coverage, dispositions = _merge_scan_inputs(
        state,
        current_issues,
        resolved_options,
        now=now,
        previous_potentials=previous_potentials,
    )

    changed_detectors = upserted.upsert_changed | dispositions.resolve_changed
    if changed_detectors:
        _mark_stale_on_mechanical_change(
            state,
            changed_detectors=changed_detectors,
            now=now,
            previous_last_scan=previous_last_scan,
        )

    recompute_stats(
        state,
        scan_path=resolved_options.scan_path,
        subjective_integrity_target=resolved_options.subjective_integrity_target,
    )
    _record_scan_history(
        state,
        resolved_options,
        now=now,
        previous_last_scan=previous_last_scan,
        previous_snapshots=previous_snapshots,
        upserted=upserted,
        dispositions=dispositions,
    )

    return finalize_merge_scan(
        state,
        existing=upserted.existing,
        current_ids=upserted.current_ids,
        new_count=upserted.new_count,
        reopened_count=upserted.reopened_count,
        auto_resolved=dispositions.auto_resolved,
        suspect_detectors=coverage.diff_suspect,
        skipped_other_lang=dispositions.skipped_other_lang,
        resolved_out_of_scope=dispositions.resolved_out_of_scope,
        ignored_count=upserted.ignored_count,
        ignore_pattern_count=len(upserted.ignore_patterns),
        raw_issues=upserted.raw_issues,
        suppressed_pct=upserted.suppressed_pct,
    )
