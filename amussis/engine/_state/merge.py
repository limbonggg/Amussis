"""Scan merge/update operations for persisted issues state."""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast
from amussis.base.enums import Status

__all__ = [
    "MergeScanOptions",
    "merge_scan",
]

from amussis.base.registry import DETECTORS, get_detector_meta
from amussis.engine._scoring.attribution import (
    compute_score_attribution,
    scoring_item_snapshot,
)
from amussis.engine._state import recompute_stats
from amussis.engine.contracts.issues import (
    ensure_work_item_semantics,
    is_scoring_excluded_detector,
)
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
from amussis.engine.assessment_modes import TRUSTED_ASSESSMENT_MODES
from amussis.engine.contracts.state_reads import last_scan_for_lang, scan_count_for_lang
from amussis.engine.contracts.state_reads import lang_scan_metadata
from amussis.engine.contracts.issues import utc_now
from amussis.engine.contracts.state_types import (
    ScanDiff,
    StateModel,
)
from amussis.engine._state.schema import (
    ensure_state_defaults,
    validate_state_invariants,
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
        for entry in reversed(cast(Sequence[object], state_map.get("assessment_import_audit", []) or [])):
            if not isinstance(entry, dict) or entry.get("assessment_import_id") != import_id:
                continue
            scan_count = entry.get("reconciled_scan_count")
            return (
                entry.get("mode") in TRUSTED_ASSESSMENT_MODES
                and isinstance(scan_count, int)
                and not isinstance(scan_count, bool)
                and scan_count_for_lang(state_map) == scan_count + 1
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
    assessments = cast(Mapping[str, object], state.get("subjective_assessments"))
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


@dataclass
class MergeScanOptions:
    """Configuration bundle for merging a scan into persisted state."""

    lang: str | None = None
    scan_path: str | None = None
    force_resolve: bool = False
    canonical_false_positive_ids: frozenset[str] = frozenset()
    exclude: tuple[str, ...] = ()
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
    unconfirmed_detectors: frozenset[str] = frozenset()
    #: Detector ids this scan's selected phase set declares. Clean-zero
    #: carryover is intersected with it, so a detector deselected between
    #: scans is not confirmed from last scan's inventory. ``None`` falls
    #: back to the last recorded boundary set; an explicit empty set
    #: disables carryover.
    declared_detectors: frozenset[str] | None = None
    #: Detector ids a crashed phase could not confirm this scan, by real
    #: id (never phase label). Carryover excludes them even when the
    #: declared set includes them: declaring a phase's ids does not prove
    #: a crashed run executed.
    unexecuted_detectors: frozenset[str] = frozenset()
    record_scan: bool = True
    import_merge: bool = False
    deferred: bool = False
    scan_profile: str | None = None
    scoped_files: frozenset[str] | None = None
    partial_scope_label: str | None = None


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

    previous_last_scan = last_scan_for_lang(state, resolved_options.lang)
    # Attribution explains the headline delta, and the headline scores the
    # full known-open inventory -- so both snapshots read the full inventory,
    # not each scan's scope. Scoped snapshots would attribute a narrowed
    # re-scan's scope change as if carried debt had been fixed.
    previous_items = (
        scoring_item_snapshot(state["work_items"])
        if resolved_options.record_scan
        else {}
    )
    # Snapshot unconditionally: the suspect guard also needs the previous
    # scan's detector inventory (see the ran-detector derivation below).
    previous_potentials = _snapshot_potentials(state)
    previous_dimension_scores = (
        copy.deepcopy(state.get("dimension_scores"))
        if resolved_options.record_scan
        else None
    )
    previous_score = (
        state.get("objective_score") if resolved_options.record_scan else None
    )
    now = utc_now()
    # Confirmed-vs-ineligible is decided from this scan's options before any
    # record is written: a detector the scan could not confirm (reduced
    # coverage or a crashed phase) may only land scoped evidence, never a
    # complete headline, and its previous headline stays when it published
    # nothing (see ``_merge_scan_inputs``). The disposition machinery below
    # recomputes its own confirmed set from the merged inventory; this set
    # gates only the potential records.
    _record_ineligible = frozenset(
        resolved_options.unconfirmed_detectors
    ) | frozenset(resolved_options.unexecuted_detectors)
    if resolved_options.record_scan:
        _record_scan_metadata(
            state,
            now,
            lang=resolved_options.lang,
            include_slow=resolved_options.include_slow,
            scan_path=resolved_options.scan_path,
            deferred=resolved_options.deferred,
            scan_profile=resolved_options.scan_profile,
            declared_detectors=resolved_options.declared_detectors,
        )
    _new_scope = resolved_options.scan_path
    _is_file_scoped = resolved_options.scoped_files is not None
    _is_partial_scan = _is_file_scoped or (isinstance(_new_scope, str) and _new_scope not in ("", "."))
    _merge_scan_inputs(
        state,
        lang=resolved_options.lang,
        potentials=resolved_options.potentials,
        merge_potentials=resolved_options.merge_potentials,
        codebase_metrics=resolved_options.codebase_metrics,
        partial_scan=_is_partial_scan,
        ineligible_detectors=_record_ineligible,
        scan_time=now,
        scope=(resolved_options.partial_scope_label or "changed-since") if _is_file_scoped else (_new_scope if _is_partial_scan else "project"),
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
    if (
        ran_detectors is not None
        and resolved_options.include_slow
        and not resolved_options.import_merge
        and resolved_options.lang
    ):
        # Clean-zero runs: some phases publish no potentials entry when they
        # find nothing, so a successful zero is indistinguishable from
        # "never ran" in this scan's inventory alone. The previous scan's
        # inventory for this language is the phase-set evidence: with slow
        # phases included, a detector that ran last scan and has no reduced
        # coverage this scan ran clean. Genuine failures record reduced
        # coverage (``unconfirmed_detectors``) and stay suspect.
        #
        # Carryover is evidence-bounded: it only confirms ids
        # still registered globally (``DetectorMeta`` has no lang, so the
        # registry cannot prove this language's phase set — ids deregistered
        # everywhere drop here), only ids in the declared phase set, and
        # never ids a crashed phase left unexecuted
        # (``unexecuted_detectors``, by real id). The scan workflow
        # supplies both sets from its selected phases, so the label
        # fallback (a crashed phase recorded under its label) cannot
        # confirm: undeclared ids intersect out, declared-but-crashed
        # ids are unexecuted. A caller that omits the set falls back to
        # the last boundary scan's recorded phase set; with no recorded
        # set there is no carryover at all (a clean zero cannot be told
        # from a crashed phase).
        declared = resolved_options.declared_detectors
        if declared is None:
            recorded = lang_scan_metadata(
                state, resolved_options.lang
            ).get("declared_detectors")
            if isinstance(recorded, (list, tuple, set, frozenset)):
                declared = frozenset(
                    item for item in recorded
                    if isinstance(item, str) and item.strip()
                ) or None
        if declared is not None:
            unexecuted = frozenset(resolved_options.unexecuted_detectors)
            for detector in previous_potentials.get(resolved_options.lang, {}):
                if detector in unconfirmed_detectors or detector in unexecuted:
                    continue
                if is_scoring_excluded_detector(detector):
                    continue
                if detector not in DETECTORS:
                    continue
                if detector not in declared:
                    continue
                ran_detectors.add(detector)
        confirmed_detectors.update(ran_detectors)
    deregistered_detectors: set[str] = set()
    if resolved_options.potentials is not None and not resolved_options.import_merge:
        deregistered_detectors = {
            detector
            for issue in existing.values()
            if isinstance(issue, dict)
            for detector in [str(issue.get("detector") or "").strip()]
            if detector
            and detector != "unknown"
            and detector not in DETECTORS
        }
    if deregistered_detectors:
        confirmed_detectors.update(deregistered_detectors)
    transient_suspect_detectors = find_suspect_detectors(
        existing,
        current_by_detector,
        resolved_options.force_resolve,
        ran_detectors,
    ) - deregistered_detectors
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
        import_merge=resolved_options.import_merge,
        scoped_files=resolved_options.scoped_files,
    )
    if deregistered_detectors:
        for issue in existing.values():
            if (
                isinstance(issue, dict)
                and issue.get("status") == Status.AUTO_RESOLVED
                and issue.get("resolution_kind") == "scan_absent"
                and str(issue.get("detector") or "").strip()
                in deregistered_detectors
            ):
                issue["note"] = (
                    "Auto-resolved: detector "
                    f"{issue.get('detector')} is no longer registered"
                )

    changed_detectors = upsert_changed | resolve_changed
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
    if resolved_options.record_scan:
        current_dimension_scores = copy.deepcopy(state.get("dimension_scores"))
        current_score = state.get("objective_score")
        score_attribution = (
            compute_score_attribution(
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
        if issue.get("reopen_count", 0) >= 2 and issue["status"] == Status.OPEN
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
