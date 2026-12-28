"""Post-scan plan reconciliation orchestration.

Ownership split: :mod:`amussis.engine._plan.sync.post_scan` performs the
locked plan read-modify-write; this module builds the scan runtime's explicit
arguments, supplies the score-lifecycle callback, and prints/reports only
after a successful save.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from amussis.app.commands.helpers.execution_log import count_log_activity_since
from amussis.app.commands.scan.plan_reconcile_progression import (
    _append_postflight_scan_progression,
    _display_reconcile_results,
    _is_mid_cycle_scan,
)
from amussis.app.commands.scan.plan_reconcile_scores import (
    _clear_plan_start_scores_if_queue_empty,
    _mark_postflight_scan_completed_if_ready,
    _refresh_plan_start_baseline,
    _seed_plan_start_scores,
    _sync_plan_start_scores_and_log,
    _sync_postflight_scan_completion_and_log,
)
from amussis.base.exception_sets import (
    EXIT_FAILURE,
    PLAN_LOAD_EXCEPTIONS,
    CommandError,
)
from amussis.base.output.terminal import colorize
from amussis.engine.plan_ops import (
    ReconcileResult as ReconcileResult,
    active_false_positive_skip_ids,
    append_log_entry,
    collect_known_issue_ids,
    plan_path_for_state_path,
    reconcile_plan_post_scan as _engine_reconcile_plan_post_scan,
)
from amussis.engine.work_queue import queue_boundary_ready
from amussis.engine.contracts.state_reads import scan_metadata_by_lang
from amussis.engine.plan_state import load_plan, plan_lock
from amussis.state_ops import (
    append_progression_event,
    build_plan_checkpoint_event,
    build_scan_complete_event,
    execution_log_ids_since,
    last_plan_checkpoint_timestamp,
    maybe_append_entered_planning,
)

logger = logging.getLogger(__name__)


def load_scan_false_positive_skip_ids(state_path: Path | None) -> frozenset[str]:
    """Read canonical false-positive dispositions for this exact scan state."""
    if state_path is None:
        return frozenset()
    try:
        plan = load_plan(plan_path_for_state_path(state_path))
    except PLAN_LOAD_EXCEPTIONS as exc:
        logger.warning("Scan skip dispositions unavailable (plan load failed): %s", exc)
        return frozenset()
    return active_false_positive_skip_ids(plan)


def peek_scan_deferred(runtime: Any) -> bool:
    """True when this scan is not a cycle boundary (pre-merge peek).

    A plain scan whose queue still holds served substantive work defers
    every lifecycle tick: its ``scan_count`` increment folds out of
    ``lifecycle_scan_count``. Queued ids the snapshot cannot serve
    (closed, suppressed, or outside the scan path in the pre-merge
    state) do not hold the boundary. (Provisional expiry is not a
    lifecycle tick: it runs on every genuine scan regardless of this
    verdict.) ``--force-rescan`` always crosses the boundary. The plan
    read runs under the plan lock (the state lock is already held by
    the merge mutator, preserving the state -> plan order); any failure
    to read the plan fails closed — deferred — so a degraded read can
    never fire lifecycle ticks mid-cycle. A missing plan reads as empty
    through the loader, which is the boundary case. Without a readable
    runtime state the scan stays deferred rather than boundary.
    """
    if bool(getattr(runtime, "force_rescan", False)):
        return False
    state_path = getattr(runtime, "state_path", None)
    plan_path = plan_path_for_state_path(state_path)
    try:
        with plan_lock(plan_path):
            plan = load_plan(plan_path)
    except (*PLAN_LOAD_EXCEPTIONS, CommandError):
        logger.debug(
            "Scan boundary peek failed; treating this scan as deferred",
            exc_info=True,
        )
        return True
    state = getattr(runtime, "state", None)
    if not isinstance(state, dict):
        # No loaded state to prove served work against: fail closed
        # (deferred) rather than reading an unknown queue as boundary.
        return True
    known_ids, unreadable_sibling = collect_known_issue_ids(
        Path(state_path) if state_path else None, state
    )
    return not queue_boundary_ready(
        state, plan, other_state_ids=known_ids, has_unreadable_sibling=unreadable_sibling
    )


def _append_scan_complete_progression(runtime: Any, plan: Any, outcome: Any) -> None:
    """Append scan_complete (and entered_planning_mode) after a saved scan."""
    try:
        # Attribution windows on the boundary: a deferred scan's window would
        # start at the frozen boundary timestamp and re-report the same
        # cycle activity on every mid-queue scan. Deferred scans report no
        # cycle attribution; the boundary scan attributes the whole window.
        deferred_scan = bool(getattr(runtime, "deferred_scan", False))
        if deferred_scan:
            execution_summary = None
            resolved_ids, skipped_ids = [], []
        else:
            prev_last_scan = getattr(runtime, "prev_last_scan", None)
            execution_summary = count_log_activity_since(plan, prev_last_scan)
            resolved_ids, skipped_ids = execution_log_ids_since(plan, prev_last_scan)
        append_progression_event(
            build_scan_complete_event(
                runtime.state,
                getattr(runtime, "scan_diff", None) or {},
                lang=runtime.lang.name if getattr(runtime, "lang", None) else None,
                phase_before=outcome.phase_before,
                phase_after=outcome.phase_after,
                execution_summary=execution_summary,
                prev_dimension_scores=getattr(runtime, "prev_dim_scores", None),
                resolved_ids=resolved_ids or None,
                skipped_ids=skipped_ids or None,
                deferred=deferred_scan,
            )
        )
    except Exception:
        logger.warning("Failed to append scan_complete progression event", exc_info=True)

    try:
        maybe_append_entered_planning(
            runtime.state,
            plan,
            source_command="scan",
            trigger_action="reconcile_plan",
            issue_ids=None,
            phase_before=outcome.phase_before,
        )
    except Exception:
        logger.warning("Failed to append entered_planning_mode progression event", exc_info=True)


_LEGACY_STAMP_KEYS = ("last_measurement_scan", "measure_only_scans_since_baseline")


def _runtime_scan_key(runtime: Any) -> str:
    lang_name = getattr(getattr(runtime, "lang", None), "name", None)
    if isinstance(lang_name, str) and lang_name.strip():
        return lang_name.strip().lower()
    return ""


def _single_stamp_entry(
    entries: dict[str, dict[str, Any]],
) -> tuple[str, dict[str, Any]] | None:
    if len(entries) != 1:
        return None
    only_key, only_entry = next(iter(entries.items()))
    # The unknown bucket is never a scanned-lang proxy: the writer
    # resolves its own lang independently and mints that entry.
    if only_key == "unknown":
        return None
    return only_key, only_entry


def _resolve_stamp_target(
    runtime: Any, state: Any
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], str, dict[str, Any]] | None:
    metadata = state.get("scan_metadata")
    if not isinstance(metadata, dict):
        return None
    entries = scan_metadata_by_lang(state)
    key = _runtime_scan_key(runtime)
    entry = entries.get(key) if key else None
    if entry is None:
        resolved = _single_stamp_entry(entries)
        if resolved is None:
            return None
        key, entry = resolved
    return metadata, entries, key, entry


def _stamp_boundary_governing_metadata(runtime: Any, entry: dict[str, Any]) -> None:
    # The peeked-deferred merge withheld the boundary stamps: write
    # this scan's governing profile/declared set exactly as the
    # boundary writer would, so the predecessor boundary's stamps do
    # not keep governing a cycle this scan actually opened.
    profile = getattr(runtime, "profile", None)
    if isinstance(profile, str) and profile.strip().lower() in {"objective", "full", "ci"}:
        entry["scan_profile"] = profile.strip().lower()
        entry.pop("profile", None)
    declared = getattr(runtime, "declared_detectors", None)
    if declared is not None:
        entry["declared_detectors"] = sorted(
            {
                item.strip()
                for item in declared
                if isinstance(item, str) and item.strip()
            }
        )


def _apply_boundary_stamp_correction(
    runtime: Any, metadata: dict[str, Any], entries: dict[str, dict[str, Any]],
    key: str, entry: dict[str, Any], now_ts: Any,
) -> None:
    entry["deferred_scans_since_boundary"] = 0
    entry["last_deferred_scan"] = None
    if isinstance(now_ts, str):
        entry["last_scan"] = now_ts
    for legacy_key in _LEGACY_STAMP_KEYS:
        metadata.pop(legacy_key, None)
    _stamp_boundary_governing_metadata(runtime, entry)
    if key != "unknown":
        unknown_entry = entries.get("unknown")
        if unknown_entry is not None:
            unknown_entry["deferred_scans_since_boundary"] = 0


def _baseline_stamp_snapshot(
    runtime: Any, key: str
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    baseline = getattr(runtime, "state_baseline", None) or {}
    prev_meta = baseline.get("scan_metadata") if isinstance(baseline, dict) else None
    if not isinstance(prev_meta, dict):
        prev_meta = None
    prev_entry = prev_meta.get(key) if prev_meta is not None else None
    if not isinstance(prev_entry, dict):
        prev_entry = {}
    return prev_meta, prev_entry


def _restore_legacy_stamp_keys(
    metadata: dict[str, Any], prev_meta: dict[str, Any] | None
) -> None:
    for legacy_key in _LEGACY_STAMP_KEYS:
        if prev_meta is not None and legacy_key in prev_meta:
            metadata[legacy_key] = prev_meta[legacy_key]
        else:
            metadata.pop(legacy_key, None)


def _restore_governing_metadata(entry: dict[str, Any], prev_entry: dict[str, Any]) -> None:
    # The peeked-boundary merge stamped this scan's profile/declared;
    # truth-deferred means the predecessor boundary's govern, so
    # restore them (or their absence) from the baseline snapshot.
    for stamp_key in ("scan_profile", "profile", "declared_detectors"):
        if stamp_key in prev_entry:
            entry[stamp_key] = prev_entry[stamp_key]
        else:
            entry.pop(stamp_key, None)


def _restore_unknown_deferred_count(
    entries: dict[str, dict[str, Any]], prev_meta: dict[str, Any] | None
) -> None:
    unknown_entry = entries.get("unknown")
    prev_unknown = prev_meta.get("unknown") if prev_meta is not None else None
    if unknown_entry is None or not isinstance(prev_unknown, dict):
        return
    if "deferred_scans_since_boundary" in prev_unknown:
        unknown_entry["deferred_scans_since_boundary"] = prev_unknown[
            "deferred_scans_since_boundary"
        ]
    else:
        unknown_entry.pop("deferred_scans_since_boundary", None)


def _apply_deferred_stamp_correction(
    runtime: Any, metadata: dict[str, Any], entries: dict[str, dict[str, Any]],
    key: str, entry: dict[str, Any], now_ts: Any,
) -> None:
    prev_meta, prev_entry = _baseline_stamp_snapshot(runtime, key)
    _restore_legacy_stamp_keys(metadata, prev_meta)
    prior = prev_entry.get("deferred_scans_since_boundary")
    entry["deferred_scans_since_boundary"] = (
        prior + 1
        if isinstance(prior, int) and not isinstance(prior, bool)
        else 1
    )
    if isinstance(now_ts, str):
        entry["last_deferred_scan"] = now_ts
    entry["last_scan"] = prev_entry.get("last_scan")
    _restore_governing_metadata(entry, prev_entry)
    if key != "unknown":
        _restore_unknown_deferred_count(entries, prev_meta)


def _correct_deferred_stamps(runtime: Any, boundary_crossed: bool) -> None:
    """Align merge stamps with the post-structural verdict on a peek flip.

    The peek only predicts merge-time options. When structural
    reconciliation flips the verdict, the per-language stamps the merge
    wrote must match truth before the boundary pipeline or the
    seed/postflight ticks in ``sync_cycle_meta`` read the folded count,
    so this runs immediately after the verdict: a truth-boundary scan
    clears the entry's deferred markers, pops the flat legacy keys,
    advances the entry's ``last_scan`` and stamps the governing
    profile/declared set the deferred merge withheld; a truth-deferred
    scan restores the pre-scan fold (from the runtime's
    ``state_baseline`` snapshot), freezes the entry's ``last_scan`` and
    restores the predecessor's governing profile/declared stamps.
    Both flips also mirror the writer's ``unknown``-bucket absorb
    (boundary zeroes its deferred counter; deferred restores the baseline
    count) — live other-lang
    counters stay untouched. Structural reconciliation runs before the
    verdict by necessity: its readers (skip resurfacing) consume the
    peek-stamped fold before this correction can run, so a drain-flip
    resurface can lag one scan by fold design. Every later reader —
    the boundary pipeline, the seed/postflight ticks, and the
    force-rescan carry-forward (announced early, since that verdict is
    known upfront) — reads the corrected count. History rows need no
    correction: merges append them either way. Provisional expiry needs
    no correction either: it runs pre-merge on every genuine scan,
    independently of the peek verdict.
    """
    peeked = getattr(runtime, "deferred_scan", None)
    if peeked is None or bool(peeked) != bool(boundary_crossed):
        return
    runtime.deferred_scan = not boundary_crossed
    target = _resolve_stamp_target(runtime, runtime.state)
    if target is None:
        return
    metadata, entries, key, entry = target
    now_ts = entry.get("last_deferred_scan") or entry.get("last_scan")
    if boundary_crossed:
        _apply_boundary_stamp_correction(runtime, metadata, entries, key, entry, now_ts)
    else:
        _apply_deferred_stamp_correction(runtime, metadata, entries, key, entry, now_ts)


def _sync_cycle_meta(
    plan: Any, state: Any, boundary_crossed: bool, *, force_rescan: bool
) -> tuple[bool, bool]:
    # Both lifecycle ticks are phase transitions, not measurement:
    # seeding/clearing the plan-start baseline and marking the
    # postflight scan complete fire only at the cycle boundary.
    # Structural reconciliation (rekey/queue structure) still runs in
    # the engine; skip resurfacing reads the folded lifecycle count,
    # so a deferred scan never ages a skip past its threshold.
    if not boundary_crossed:
        return False, False
    changed = False
    if force_rescan:
        if _refresh_plan_start_baseline(plan, state):
            append_log_entry(plan, "seed_start_scores", actor="system", detail={})
            changed = True
    elif _sync_plan_start_scores_and_log(plan, state):
        changed = True
    postflight_changed = _sync_postflight_scan_completion_and_log(plan, state)
    return changed, postflight_changed


def _append_plan_checkpoint_progression(
    runtime: Any, plan: Any, outcome: Any, result: Any
) -> None:
    if result is None or result.checkpoint_plan_start is None:
        return
    try:
        last_cp_ts = last_plan_checkpoint_timestamp()
        cp_resolved, cp_skipped = execution_log_ids_since(plan, last_cp_ts)
        cp_exec_summary = count_log_activity_since(plan, last_cp_ts)
        append_progression_event(
            build_plan_checkpoint_event(
                runtime.state,
                plan,
                phase_before=outcome.phase_before,
                phase_after=outcome.phase_after,
                trigger="no_subjective_review_needed",
                source_command="scan",
                plan_start_scores_snapshot=result.checkpoint_plan_start,
                prev_plan_start_scores_snapshot=result.checkpoint_prev_start,
                resolved_since_last=cp_resolved or None,
                skipped_since_last=cp_skipped or None,
                execution_summary=cp_exec_summary,
            )
        )
    except Exception:
        logger.warning(
            "Failed to append plan_checkpoint progression event", exc_info=True
        )


def _report_reconcile_outcome(
    runtime: Any, outcome: Any, plan: Any, result: Any, *, force_rescan: bool
) -> None:
    if outcome.resurfaced_count:
        print(
            colorize(
                f"  Plan: {outcome.resurfaced_count} skipped item(s) re-surfaced after "
                "review period.",
                "cyan",
            )
        )
    if result is not None:
        _display_reconcile_results(
            result,
            plan,
            mid_cycle=(
                _is_mid_cycle_scan(plan, runtime.state, runtime.state_path)
                or force_rescan
            ),
        )
    if outcome.rescan_reset_count:
        print(
            colorize(
                f"  Plan: force-rescan — removed {outcome.rescan_reset_count} synthetic "
                "item(s) and reset cycle state.",
                "yellow",
            )
        )
    if outcome.postflight_changed:
        _append_postflight_scan_progression(
            runtime.state,
            phase_before=outcome.phase_before,
            phase_after=outcome.phase_after,
        )
    _append_plan_checkpoint_progression(runtime, plan, outcome, result)
    _append_scan_complete_progression(runtime, plan, outcome)


def reconcile_plan_post_scan(
    runtime: Any, *, persist_state: Callable[[], None] | None = None
) -> None:
    """Reconcile plan queue metadata and report the engine outcome.

    The engine holds the plan lock across load -> mutations -> save while the
    scan holds the state lock, preserving the state -> plan order.
    """
    force_rescan = bool(getattr(runtime, "force_rescan", False))

    def sync_cycle_meta(plan, state, boundary_crossed):
        return _sync_cycle_meta(plan, state, boundary_crossed, force_rescan=force_rescan)

    try:
        outcome = _engine_reconcile_plan_post_scan(
            plan_path=plan_path_for_state_path(runtime.state_path),
            state=runtime.state,
            state_path=runtime.state_path,
            config=runtime.config,
            force_rescan=force_rescan,
            persist_state=persist_state,
            sync_cycle_meta=sync_cycle_meta,
            on_boundary_verdict=lambda boundary_crossed: _correct_deferred_stamps(
                runtime, boundary_crossed
            ),
        )
    except TimeoutError as exc:
        raise CommandError(
            "Could not reconcile the plan: another amussis command holds its "
            f"lock ({exc}). Retry once that command finishes.",
            exit_code=EXIT_FAILURE,
        ) from exc

    if outcome is None:
        return

    plan = outcome.plan
    result = outcome.result
    if outcome.save_succeeded or (not outcome.dirty and not outcome.rolled_back):
        _report_reconcile_outcome(runtime, outcome, plan, result, force_rescan=force_rescan)


__all__ = [
    "_append_postflight_scan_progression",
    "_clear_plan_start_scores_if_queue_empty",
    "_display_reconcile_results",
    "_is_mid_cycle_scan",
    "_mark_postflight_scan_completed_if_ready",
    "_refresh_plan_start_baseline",
    "_seed_plan_start_scores",
    "_sync_plan_start_scores_and_log",
    "_sync_postflight_scan_completion_and_log",
    "load_scan_false_positive_skip_ids",
    "peek_scan_deferred",
    "reconcile_plan_post_scan",
]
