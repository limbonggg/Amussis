"""Scan merge/update operations for persisted issues state."""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

__all__ = [
    "MergeScanOptions",
    "merge_scan",
]

from amussis.base.registry import DETECTORS, get_detector_meta
from amussis.engine._scoring.attribution import (
    compute_score_attribution,
    scoring_item_snapshot,
)
from amussis.engine._state import _recompute_stats
from amussis.engine._state.issue_semantics import ensure_work_item_semantics
from amussis.engine._state.merge_history import (
    _append_scan_history,
    _build_merge_diff,
    _compute_suppression,
    _merge_scan_inputs,
    _record_scan_metadata,
)
from amussis.engine._state.merge_issues import (
    apply_semantic_corrections,
    verify_disappeared,
    find_suspect_detectors,
    upsert_issues,
    verify_disappeared,
)
from amussis.engine._state.schema import (
    ScanDiff,
    StateModel,
    ensure_state_defaults,
    utc_now,
    validate_state_invariants,
)
from amussis.engine._state.scope import path_scoped_issues, scan_path_of


def _latest_trusted_assessment_import_timestamp(state: StateModel) -> str:
    """Return the newest trusted assessment-import timestamp, if present."""
    for raw_entry in reversed(state.get("assessment_import_audit", []) or []):
        if not isinstance(raw_entry, dict):
            continue
        if raw_entry.get("mode") not in {"trusted_internal", "attested_external"}:
            continue
        timestamp = str(raw_entry.get("timestamp", "")).strip()
        if timestamp:
            return timestamp
    return ""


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
    import_id = payload.get("assessment_import_id")
    if import_id:
        # Imports perform their own merge and timestamp assessments before
        # appending the audit. Bind the first follow-up scan to that exact
        # import instead of depending on clock ordering between those writes.
        for entry in reversed((state or {}).get("assessment_import_audit", []) or []):
            if not isinstance(entry, dict) or entry.get("assessment_import_id") != import_id:
                continue
            scan_count = entry.get("reconciled_scan_count")
            return (
                entry.get("mode") in {"trusted_internal", "attested_external"}
                and isinstance(scan_count, int)
                and not isinstance(scan_count, bool)
                and (state or {}).get("scan_count") == scan_count + 1
            )
        return False
    if previous_last_scan == "" or latest_trusted_import_ts == "":
        return False
    if latest_trusted_import_ts <= previous_last_scan:
        return False
    assessed_at = str(payload.get("assessed_at", "")).strip()
    if assessed_at == "":
        return False
    return assessed_at >= latest_trusted_import_ts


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
    assessments = state.get("subjective_assessments")
    if not isinstance(assessments, dict) or not assessments:
        return

    affected_dims: set[str] = set()
    for detector in changed_detectors:
        meta = DETECTORS.get(detector)
        if meta is None or not meta.marks_dims_stale:
            continue
        det_meta = get_detector_meta(detector)
        dims = det_meta.subjective_dimensions if det_meta else ()
        if dims:
            affected_dims.update(dims)
            continue
        # Safety fallback for newly added "marks_dims_stale" detectors that
        # have not declared fine-grained dimension mappings yet.
        affected_dims.update(
            dim
            for dim in assessments
            if isinstance(dim, str) and dim.strip()
        )

    if not affected_dims:
        return

    latest_trusted_import_ts = _latest_trusted_assessment_import_timestamp(state)
    for dimension in sorted(affected_dims):
        if dimension not in assessments:
            continue
        payload = assessments[dimension]
        if not isinstance(payload, dict):
            continue
        # Don't overwrite if already stale
        if payload.get("needs_review_refresh"):
            continue
        if _preserve_fresh_assessment_on_reconcile(
            payload,
            previous_last_scan=previous_last_scan,
            latest_trusted_import_ts=latest_trusted_import_ts,
            state=state,
        ):
            continue
        payload["needs_review_refresh"] = True
        payload["refresh_reason"] = "mechanical_issues_changed"
        payload["stale_since"] = now


def _snapshot_potentials(state: StateModel) -> dict[str, dict[str, int]]:
    """Copy the per-language denominator maps before the merge rewrites them.

    ``_merge_scan_inputs`` replaces ``state["potentials"][lang]`` wholesale, so
    the "before" side of the attribution diff has to be copied first. Only one
    level of nesting is copied because the merge replaces inner dicts rather
    than mutating them.
    """
    raw = state.get("potentials")
    if not isinstance(raw, dict):
        return {}
    return {
        str(lang): dict(payload)
        for lang, payload in raw.items()
        if isinstance(payload, dict)
    }


@dataclass
class MergeScanOptions:
    """Configuration bundle for merging a scan into persisted state."""

    lang: str | None = None
    scan_path: str | None = None
    force_resolve: bool = False
    canonical_false_positive_ids: frozenset[str] = frozenset()
    exclude: tuple[str, ...] = ()
    # Operator-attested subset of ``exclude`` (patterns recorded by
    # ``amussis exclude``). A file matching only a scan-time ``--exclude``
    # still auto-resolves, but as ``scan_excluded`` — not a verified kind.
    attested_excludes: tuple[str, ...] = ()
    potentials: dict[str, int] | None = None
    merge_potentials: bool = False
    codebase_metrics: dict[str, Any] | None = None
    include_slow: bool = True
    ignore: list[str] | None = None
    ignore_metadata: dict[str, Any] | None = None
    subjective_integrity_target: float | None = None
    project_root: str | None = None
    zone_map: Any | None = None
    semantic_corrections: dict[str, dict[str, str]] | None = None
    # Detector ids whose coverage this scan reduced. A reduced detector did not
    # produce a complete answer, so neither a current finding from another rule
    # nor ``force_resolve`` may treat its silence as evidence of absence.
    # Appended last so positional construction of the exported dataclass keeps
    # its historical argument order.
    unconfirmed_detectors: frozenset[str] = frozenset()
    # Review imports reuse this merge to upsert their findings, but an import
    # is not a scan. Only a real scan may advance the scan ledger
    # (``last_scan``, ``scan_count``, ``tool_hash``/``tool_version``,
    # ``scan_path``, ``scan_completeness``) or append ``scan_history``.
    # Import doors pass False; scan doors leave the default.
    record_scan: bool = True


def merge_scan(
    state: StateModel,
    current_issues: list[dict],
    options: MergeScanOptions | None = None,
) -> ScanDiff:
    """Merge a fresh scan into existing state and return a diff summary."""
    ensure_state_defaults(state)
    for issue in current_issues:
        if isinstance(issue, dict):
            ensure_work_item_semantics(issue)
    resolved_options = options or MergeScanOptions()

    previous_last_scan = str(state.get("last_scan", "") or "")
    # Attribution compares the pre-merge inventory with the post-merge one, so
    # both "before" inputs are captured here: `_record_scan_metadata` overwrites
    # `scan_path`, `_merge_scan_inputs` replaces the denominators, and the merge
    # mutates the work items in place immediately afterwards. A merge that is
    # not a scan records no history, so there is nothing to attribute.
    previous_items = (
        scoring_item_snapshot(
            path_scoped_issues(state["work_items"], scan_path_of(state))
        )
        if resolved_options.record_scan
        else {}
    )
    previous_potentials = (
        _snapshot_potentials(state) if resolved_options.record_scan else {}
    )
    # The persisted dimension rows the previous scan published, carried ones
    # included. A partial scan leaves the skipped dimensions in this map while
    # `_recompute_stats` rebuilds only the measured ones, so attribution needs
    # both sides' maps to keep the pool the published pair was computed from.
    previous_dimension_scores = (
        copy.deepcopy(state.get("dimension_scores"))
        if resolved_options.record_scan
        else None
    )
    # The score the state displays right now. A scan that measures nothing
    # carries it forward, so the next real scan must compare against this
    # value, not against the unscanned default.
    previous_score = (
        state.get("objective_score") if resolved_options.record_scan else None
    )
    now = utc_now()
    if resolved_options.record_scan:
        _record_scan_metadata(
            state,
            now,
            lang=resolved_options.lang,
            include_slow=resolved_options.include_slow,
            scan_path=resolved_options.scan_path,
        )
    _merge_scan_inputs(
        state,
        lang=resolved_options.lang,
        potentials=resolved_options.potentials,
        merge_potentials=resolved_options.merge_potentials,
        codebase_metrics=resolved_options.codebase_metrics,
    )

    existing = state["work_items"]
    ignore_patterns = list(resolved_options.ignore or [])
    ignore_metadata = dict(resolved_options.ignore_metadata or {})
    current_ids, new_count, reopened_count, current_by_detector, ignored_count, upsert_changed = (
        upsert_issues(
            existing,
            current_issues,
            ignore_patterns,
            now,
            lang=resolved_options.lang,
            ignore_metadata=ignore_metadata,
            canonical_false_positive_ids=resolved_options.canonical_false_positive_ids,
        )
    )

    raw_issues = len(current_issues)
    suppressed_pct = _compute_suppression(raw_issues, ignored_count)

    unconfirmed_detectors = frozenset(resolved_options.unconfirmed_detectors)
    ran_detectors = (
        set(resolved_options.potentials.keys()) - unconfirmed_detectors
        if resolved_options.potentials is not None
        else None
    )
    confirmed_detectors = set(current_by_detector) - unconfirmed_detectors
    if ran_detectors is not None:
        confirmed_detectors.update(ran_detectors)
    transient_suspect_detectors = find_suspect_detectors(
        existing,
        current_by_detector,
        resolved_options.force_resolve,
        ran_detectors,
    )
    # Reduced coverage is not a transient miss: the detector did not report a
    # complete answer. It blocks absence inference (the ids are already out of
    # ``confirmed_detectors``) and detector semantic corrections, but it must
    # not veto independently established facts such as a deleted file, a zone
    # policy, or an attested exclusion. ``verify_disappeared`` and the public
    # diff's "returned 0 — likely transient" line therefore get the
    # transient-only set; reduced coverage is explained by ``scan_coverage``.
    suspect_detectors = transient_suspect_detectors | unconfirmed_detectors
    diff_suspect_detectors = transient_suspect_detectors - unconfirmed_detectors
    semantic_correction_ids = apply_semantic_corrections(
        existing,
        current_ids,
        resolved_options.semantic_corrections,
        now,
        lang=resolved_options.lang,
        scan_path=resolved_options.scan_path,
        confirmed_detectors=confirmed_detectors,
        suspect_detectors=suspect_detectors,
    )
    auto_resolved, skipped_other_lang, resolved_out_of_scope, resolve_changed = verify_disappeared(
        existing,
        current_ids,
        diff_suspect_detectors,
        now,
        lang=resolved_options.lang,
        scan_path=resolved_options.scan_path,
        exclude=resolved_options.exclude,
        attested_excludes=resolved_options.attested_excludes,
        project_root=resolved_options.project_root,
        zone_map=resolved_options.zone_map,
        confirmed_detectors=confirmed_detectors,
        semantic_correction_ids=semantic_correction_ids,
    )

    # Mark subjective assessments stale when mechanical issues changed.
    changed_detectors = upsert_changed | resolve_changed
    if changed_detectors:
        _mark_stale_on_mechanical_change(
            state,
            changed_detectors=changed_detectors,
            now=now,
            previous_last_scan=previous_last_scan,
        )

    _recompute_stats(
        state,
        scan_path=resolved_options.scan_path,
        subjective_integrity_target=resolved_options.subjective_integrity_target,
    )
    if resolved_options.record_scan:
        # The pair and the dimension rows this scan published. Passing them
        # keeps attribution on the numbers the entry beside it records:
        # `_recompute_stats` carries dimensions a partial scan skipped, so
        # re-deriving the pair from the current potentials alone would drop
        # their weight and contradict the persisted `objective_score`.
        current_dimension_scores = copy.deepcopy(state.get("dimension_scores"))
        current_score = state.get("objective_score")
        # Attribution explains a movement *between* scans. A first scan has no
        # previous measurement to compare with -- the "movement" from the
        # default 100 is the measurement itself -- so it records none.
        score_attribution = (
            compute_score_attribution(
                previous_items,
                scoring_item_snapshot(
                    path_scoped_issues(
                        state["work_items"], resolved_options.scan_path
                    )
                ),
                previous_potentials,
                _snapshot_potentials(state),
                mode="lenient",
                previous_score=previous_score,
                current_score=current_score,
                previous_dimension_scores=previous_dimension_scores,
                current_dimension_scores=current_dimension_scores,
            ).to_payload()
            if previous_last_scan
            else None
        )
        _append_scan_history(
            state,
            now=now,
            lang=resolved_options.lang,
            new_count=new_count,
            auto_resolved=auto_resolved,
            ignored_count=ignored_count,
            raw_issues=raw_issues,
            suppressed_pct=suppressed_pct,
            ignore_pattern_count=len(ignore_patterns),
            score_attribution=score_attribution,
        )

    chronic_reopeners = [
        issue
        for issue in existing.values()
        if issue.get("reopen_count", 0) >= 2 and issue["status"] == "open"
    ]

    validate_state_invariants(state)
    return _build_merge_diff(
        new_count=new_count,
        auto_resolved=auto_resolved,
        reopened_count=reopened_count,
        current_ids=current_ids,
        suspect_detectors=diff_suspect_detectors,
        chronic_reopeners=chronic_reopeners,
        skipped_other_lang=skipped_other_lang,
        resolved_out_of_scope=resolved_out_of_scope,
        ignored_count=ignored_count,
        ignore_pattern_count=len(ignore_patterns),
        raw_issues=raw_issues,
        suppressed_pct=suppressed_pct,
    )
