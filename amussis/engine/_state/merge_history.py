"""Scan metadata/history helpers for merge operations."""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any, cast

from amussis.base.coercions import (
    coerce_mapping,
    coerce_non_negative_int,
    coerce_number,
    coerce_percent,
    coerce_sequence,
)
from amussis.base.registry import DETECTORS
from amussis.base.tooling import compute_tool_hash, current_tool_version
from amussis.engine.contracts.issues import is_scoring_excluded_detector
from amussis.engine.potential_api import updated_potential_record
from amussis.engine.contracts.state_types import (
    SCAN_METADATA_RESERVED_KEYS,
    ScanDiff,
    ScanHistoryEntry,
    ScanMetadataModel,
    StateModel,
)
from amussis.engine.state_lang import resolve_state_lang


def _record_scan_metadata(
    state: StateModel,
    now: str,
    *,
    lang: str | None,
    include_slow: bool,
    scan_path: str | None,
    deferred: bool = False,
    scan_profile: str | None = None,
    declared_detectors: frozenset[str] | None = None,
) -> None:
    """Advance one language's scan ledger for a completed real scan.

    Review imports share the merge machinery but are not scans; they call
    ``merge_scan`` with ``record_scan=False``. Only this function may advance
    the per-language entry under ``scan_metadata[lang]`` and the tool
    metadata beside it.

    A deferred (mid-queue) scan still counts as a scan: its entry's
    ``scan_count`` advances (progression trim cadence, wontfix decay and the
    fresh-assessment preservation window key off it, and the detector cache
    invalidates on file fingerprints, never on this counter). Lifecycle
    readers — scan gate, postflight marker, skip resurfacing — do not
    consume the raw counter: they read the folded ``lifecycle_scan_count``
    so a deferred scan never ages a skip nor reads as the cycle's scan.
    What must not advance is the *lifecycle* reading of the counter: the
    boundary scan's timestamp stays in the entry's ``last_scan``, and the
    deferred scan's own freshness is recorded under the entry's
    ``last_deferred_scan`` instead, so consumers can tell mechanical truth
    was refreshed without a lifecycle scan. The folding itself lives in
    ``lifecycle_scan_count`` — lifecycle predicates consume that folded
    count and never fold again, so a deferred scan can never read as the
    cycle's post-plan scan. The next boundary scan clears both deferred
    markers in the entry: its ``last_scan`` then covers them.
    """
    normalized_lang = lang.strip().lower() if isinstance(lang, str) and lang.strip() else None
    resolved_lang = normalized_lang or resolve_state_lang(state) or "unknown"
    if resolved_lang in SCAN_METADATA_RESERVED_KEYS:
        resolved_lang = "unknown"
    state["tool_hash"] = compute_tool_hash()
    state["tool_version"] = current_tool_version()
    if lang:
        state.setdefault("scan_completeness", {})[resolved_lang] = (
            "full" if include_slow else "fast"
        )
    existing = state.get("scan_metadata")
    metadata: dict[str, Any] = (
        cast(dict[str, Any], existing) if isinstance(existing, dict) else {}
    )
    raw_entry = metadata.get(resolved_lang)
    entry: dict[str, Any] = (
        dict(raw_entry)
        if isinstance(raw_entry, dict)
        else {
            "scan_path": None,
            "last_scan": None,
            "scan_count": 0,
            "deferred_scans_since_boundary": 0,
            "last_deferred_scan": None,
        }
    )
    entry["scan_path"] = scan_path
    prior_count = entry.get("scan_count")
    entry["scan_count"] = (
        prior_count + 1
        if isinstance(prior_count, int) and not isinstance(prior_count, bool) and prior_count >= 0
        else 1
    )
    if deferred:
        entry["last_deferred_scan"] = now
        prior = entry.get("deferred_scans_since_boundary")
        entry["deferred_scans_since_boundary"] = (
            int(prior) + 1
            if isinstance(prior, int) and not isinstance(prior, bool)
            else 1
        )
    else:
        entry["last_scan"] = now
        entry["deferred_scans_since_boundary"] = 0
        entry["last_deferred_scan"] = None
        # The effective profile is lifecycle presentation state: only a
        # boundary scan stamps it, so a deferred scan leaves the profile
        # governing the current cycle untouched.
        if isinstance(scan_profile, str) and scan_profile.strip().lower() in {
            "objective",
            "full",
            "ci",
        }:
            entry["scan_profile"] = scan_profile.strip().lower()
            entry.pop("profile", None)
        # The declared phase set is boundary-scan evidence too: only a
        # boundary scan restamps it, so a deferred scan cannot shrink the
        # coverage denominator mid-cycle. ``None`` (direct callers) keeps
        # whatever a previous boundary scan recorded.
        if declared_detectors is not None:
            entry["declared_detectors"] = sorted(
                {
                    item.strip()
                    for item in declared_detectors
                    if isinstance(item, str) and item.strip()
                }
            )
        metadata.pop("last_measurement_scan", None)
        metadata.pop("measure_only_scans_since_baseline", None)
        # The "unknown" bucket holds only pre-migration deferred history;
        # no scan will ever stamp that language again, so this boundary
        # absorbs it. Other languages' live counters count since their
        # own last boundary and stay untouched.
        unknown_entry = metadata.get("unknown")
        if resolved_lang != "unknown" and isinstance(unknown_entry, dict):
            unknown_entry["deferred_scans_since_boundary"] = 0
    metadata[resolved_lang] = entry
    state["scan_metadata"] = cast(ScanMetadataModel, metadata)


def carried_clean_zero_detectors(
    previous_map: Mapping[str, object],
    potentials: Mapping[str, object] | None,
    *,
    include_slow: bool,
    import_merge: bool,
    unconfirmed_detectors: frozenset[str],
    unexecuted_detectors: frozenset[str],
    declared_detectors: frozenset[str] | None,
) -> frozenset[str]:
    """Prior-inventory detectors proven to have run clean this scan.

    A detector present in last scan's inventory but absent from this scan's
    potentials map ran with zero findings only when slow phases were included
    and this is a real scan merge. The evidence stays bounded: the detector
    must still be registered globally, not scoring-excluded, not unconfirmed
    or unexecuted, and — when the caller supplies the scan's declared phase
    set — declared by this scan.
    """
    if potentials is None or not include_slow or import_merge:
        return frozenset()
    if not potentials and declared_detectors is None:
        # Legacy callers pass an empty map to mean "this scan measured
        # nothing", not "every prior detector ran clean". Without an
        # explicit declared phase set there is no evidence to tell the two
        # apart, so carry nothing.
        return frozenset()
    carried: set[str] = set()
    for detector in previous_map:
        if detector in potentials:
            continue
        if detector in unconfirmed_detectors or detector in unexecuted_detectors:
            continue
        if is_scoring_excluded_detector(detector):
            continue
        if detector not in DETECTORS:
            continue
        if declared_detectors is not None and detector not in declared_detectors:
            continue
        carried.add(detector)
    return frozenset(carried)


def _merge_scan_inputs(
    state: StateModel,
    *,
    lang: str | None,
    potentials: dict[str, int] | None,
    merge_potentials: bool,
    codebase_metrics: dict | None,
    partial_scan: bool = False,
    unconfirmed_detectors: frozenset[str] = frozenset(),
    scan_time: str | None = None,
    scope: str | None = None,
    preserve_potentials: frozenset[str] = frozenset(),
) -> None:
    if potentials is not None and lang:
        all_potentials = state.setdefault("potentials", {})
        previous = all_potentials.get(lang)
        previous_map: dict[str, object] = (
            dict(previous) if isinstance(previous, dict) else {}
        )
        # Replace mode drops detectors this scan did not report; merge and
        # partial modes keep their records untouched. A partial scan
        # refreshed only its scope, but the headline scores the full
        # known-open inventory, so its writes are scoped evidence only and
        # the widest known headline denominators stand until a full-scope
        # scan re-measures them (the scope-washing inflation guard). An
        # unconfirmed detector's write is scoped evidence for the same
        # reason, whatever the scan's scope.
        updated: dict[str, Any] = (
            {} if not merge_potentials and not partial_scan else dict(previous_map)
        )
        if not merge_potentials and not partial_scan:
            for detector in preserve_potentials:
                if detector in previous_map:
                    updated[detector] = copy.deepcopy(previous_map[detector])
        effective_scope = scope or ("partial" if partial_scan else "project")
        for detector, raw_count in potentials.items():
            updated[detector] = updated_potential_record(
                previous_map.get(detector),
                raw_count,
                detector=detector,
                eligible=(
                    detector not in unconfirmed_detectors and not partial_scan
                ),
                scope=effective_scope,
                scan=scan_time,
            )
        all_potentials[lang] = updated

    if codebase_metrics is not None and lang:
        state.setdefault("codebase_metrics", {})[lang] = dict(codebase_metrics)


def _compute_suppression(raw_issues: int, ignored_count: int) -> float:
    return round(ignored_count / raw_issues * 100, 1) if raw_issues else 0.0


def _subjective_integrity_snapshot(integrity: Mapping[str, Any] | None) -> dict[str, object] | None:
    """Snapshot the subjective-integrity verdict into the scan history.

    ``integrity`` is persisted input, so ``matched_count`` can be a string and
    ``reset_dimensions`` a bare string. ``int(... or 0)`` raised ``ValueError``
    on ``"x"`` (crashing the scan that was recording history), and iterating a
    string counted one "reset dimension" per *character* — a silent wrong
    answer. Counts read through ``coerce_number`` (unreadable = absent) and the
    list through ``coerce_sequence`` (not a list = no resets).
    """
    if not isinstance(integrity, dict):
        return None
    resets = [
        key for key in coerce_sequence(integrity.get("reset_dimensions")) if isinstance(key, str) and key
    ]
    return {
        "status": integrity.get("status"),
        "matched_count": max(0, int(coerce_number(integrity.get("matched_count"), default=0.0))),
        "reset_count": len(resets),
        "target_score": integrity.get("target_score"),
    }


def _score_confidence_snapshot(confidence: Mapping[str, Any] | None) -> dict[str, object] | None:
    if not isinstance(confidence, dict):
        return None
    status = confidence.get("status")
    if status is None:
        return None
    detectors = confidence.get("detectors", [])
    detector_count = len(detectors) if isinstance(detectors, list) else 0
    dimensions = confidence.get("dimensions", [])
    dimension_count = len(dimensions) if isinstance(dimensions, list) else 0
    return {
        "status": status,
        "confidence": confidence.get("confidence"),
        "detector_count": detector_count,
        "dimension_count": dimension_count,
    }


def _history_score_row(data: dict) -> dict[str, float | None]:
    """One dimension's score pair for a history snapshot.

    Every value is re-read as a percentage rather than copied verbatim. A
    persisted ``"x"`` was recorded as ``"x"`` and a ``500`` as ``500`` — the
    latter then became a trend's all-time high, because ``score_trajectory``
    only checks that the value is a float. ``None`` is what the consumers
    (``_as_float``, ``dimension_trajectories``) already skip.

    An absent ``strict`` falls back to the health score (the stored
    convention, as ``_categorize_dimension_row`` does); a present-but-corrupt
    one does NOT, because strict is at most lenient — borrowing it would record
    a better-than-real measurement for a field nobody could read.
    """
    score = coerce_percent(data.get("score"))
    strict = coerce_percent(data.get("strict")) if "strict" in data else score
    return {"score": score, "strict": strict}


def _scan_score_snapshot(state: StateModel) -> dict[str, object]:
    """Copy canonical score fields into one scan-history snapshot.

    The measured snapshot, not the raw stored tuple: a scan measured only
    by incomplete potentials appends a row whose scores are None (what
    ``_history_score_row`` and the trajectory consumers already skip),
    never the seeded numeric placeholder a fresh state carries. Genuinely
    measured scores (including dirty partial-scope measurements) keep
    their numbers.

    Read through ``progression_events._scores_snapshot`` — the same-layer
    door that already owns the measured read — rather than a new
    engine→root import edge here.
    """
    from amussis.engine._state.progression_events import _scores_snapshot

    scores = _scores_snapshot(state)
    stats = coerce_mapping(state.get("stats"))
    dim_scores = coerce_mapping(state.get("dimension_scores"))
    return {
        "strict_score": scores["strict"],
        "verified_strict_score": scores["verified_strict"],
        "objective_score": scores["objective"],
        "overall_score": scores["overall"],
        "open": coerce_non_negative_int(stats.get("open"), default=0),
        "subjective_integrity": _subjective_integrity_snapshot(
            state.get("subjective_integrity")
        ),
        "score_confidence": _score_confidence_snapshot(state.get("score_confidence")),
        "dimension_scores": {
            str(name): _history_score_row(ds)
            for name, ds in dim_scores.items()
            if isinstance(ds, dict)
        }
        if dim_scores
        else None,
    }


def refresh_scan_history_scores(state: StateModel) -> None:
    """Update only this scan's history snapshot after disposition reconciliation."""
    history = state.get("scan_history")
    if not isinstance(history, list) or not history:
        return
    # Deferred scans deliberately leave the entry's ``last_scan`` frozen at
    # the previous boundary scan; their rows are stamped with the deferred
    # scan's own timestamp (mirrored in the entry's ``last_deferred_scan``;
    # legacy measurement rows carry last_measurement_scan). Matching only
    # boundary timestamps would silently no-op every deferred refresh — and
    # on a state whose first-ever scan is deferred there is none at all.
    metadata = coerce_mapping(state.get("scan_metadata"))
    # Scope by the latest row's own language: another language's entry may
    # carry the same timestamp string (second-resolution clocks collide),
    # and its reconciliation must never rewrite this row's snapshot.
    latest = history[-1]
    row_lang = latest.get("lang") if isinstance(latest, dict) else None
    row_key = row_lang.strip().lower() if isinstance(row_lang, str) else ""
    candidates = {
        ts
        for ts in (
            metadata.get("last_measurement_scan"),
            metadata.get("last_deferred_scan"),
        )
        if isinstance(ts, str) and ts
    }
    entry = metadata.get(row_key) if row_key else None
    if isinstance(entry, dict):
        candidates.update(
            ts
            for ts in (entry.get("last_scan"), entry.get("last_deferred_scan"))
            if isinstance(ts, str) and ts
        )
    if not candidates:
        return
    if isinstance(latest, dict) and latest.get("timestamp") in candidates:
        previous_objective = latest.get("objective_score")
        latest.update(cast(ScanHistoryEntry, _scan_score_snapshot(state)))
        if latest.get("objective_score") != previous_objective:
            latest.pop("score_attribution", None)


def _append_scan_history(
    state: StateModel,
    *,
    now: str,
    lang: str | None,
    new_count: int,
    auto_resolved: int,
    ignored_count: int,
    raw_issues: int,
    suppressed_pct: float,
    ignore_pattern_count: int,
    score_attribution: dict[str, Any] | None = None,
) -> None:
    """Append one history row for a completed real scan.

    Import merges pass ``record_scan=False`` to ``merge_scan`` and must never
    reach this function: a history row asserts that a scan measured the tree.
    """
    history = state.setdefault("scan_history", [])
    entry = cast(ScanHistoryEntry, {
        "timestamp": now,
        "lang": lang,
        **_scan_score_snapshot(state),
        "diff_new": new_count,
        "diff_resolved": auto_resolved,
        "ignored": ignored_count,
        "raw_issues": raw_issues,
        "suppressed_pct": suppressed_pct,
        "ignore_patterns": ignore_pattern_count,
    })
    if score_attribution is not None:
        entry["score_attribution"] = score_attribution
    history.append(entry)

    if len(history) > 20:
        state["scan_history"] = history[-20:]


def _build_merge_diff(
    *,
    new_count: int,
    auto_resolved: int,
    reopened_count: int,
    current_ids: set[str],
    suspect_detectors: set[str],
    chronic_reopeners: list[dict],
    skipped_other_lang: int,
    resolved_out_of_scope: int,
    ignored_count: int,
    ignore_pattern_count: int,
    raw_issues: int,
    suppressed_pct: float,
) -> ScanDiff:
    return {
        "new": new_count,
        "auto_resolved": auto_resolved,
        "reopened": reopened_count,
        "total_current": len(current_ids),
        "suspect_detectors": sorted(suspect_detectors) if suspect_detectors else [],
        "chronic_reopeners": chronic_reopeners,
        "skipped_other_lang": skipped_other_lang,
        "resolved_out_of_scope": resolved_out_of_scope,
        "ignored": ignored_count,
        "ignore_patterns": ignore_pattern_count,
        "raw_issues": raw_issues,
        "suppressed_pct": suppressed_pct,
    }


__all__ = [
    "_append_scan_history",
    "_build_merge_diff",
    "_compute_suppression",
    "_merge_scan_inputs",
    "_record_scan_metadata",
    "refresh_scan_history_scores",
    "_subjective_integrity_snapshot",
]
