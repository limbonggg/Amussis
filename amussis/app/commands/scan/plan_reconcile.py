"""Post-scan plan reconciliation — sync plan queue metadata after a scan merge."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from amussis import state as state_mod
from amussis.app.commands.helpers.transition_messages import emit_transition_message
from amussis.app.commands.plan.triage.completion_flow import (
    count_log_activity_since,
)
from amussis.app.commands.scan.plan_reconcile_progression import (
    _append_postflight_scan_progression,
    _apply_plan_reconciliation,
    _display_reconcile_results,
    _is_mid_cycle_scan,
    _reset_cycle_for_force_rescan,
)
from amussis.app.commands.scan.plan_reconcile_progression import (
    _plan_has_user_content as _plan_has_user_content,
)
from amussis.app.commands.scan.plan_reconcile_scores import (
    _clear_plan_start_scores_if_queue_empty,
    _mark_postflight_scan_completed_if_ready,
    _refresh_plan_start_baseline,
    _seed_plan_start_scores,
    _sync_plan_start_scores_and_log,
    _sync_postflight_scan_completion_and_log,
)
from amussis.base.config import target_strict_score_from_config
from amussis.base.coercions import coerce_mapping
from amussis.base.exception_sets import (
    EXIT_FAILURE,
    JSON_PARSE_EXCEPTIONS,
    PLAN_LOAD_EXCEPTIONS,
    CommandError,
)
from amussis.base.output.emit import emit_warning
from amussis.base.output.terminal import colorize
from amussis.engine.plan_ops import (
    ReconcileResult,
    active_false_positive_skip_ids,
    append_log_entry,
    carry_forward_subjective_review,
    current_lifecycle_phase,
    live_planned_queue_empty,
    reconcile_plan,
    reconcile_plan_after_scan,
)
from amussis.state_scoring import recompute_stats
from amussis.state_compat import refresh_scan_history_scores
from amussis.state_compat import (
    execution_log_ids_since,
    append_progression_event,
    build_plan_checkpoint_event,
    build_scan_complete_event,
    last_plan_checkpoint_timestamp,
    maybe_append_entered_planning,
)
from amussis.state_io import work_items_of
from amussis.engine.plan_state import load_plan, plan_lock, save_plan

logger = logging.getLogger(__name__)

_PLAN_LOCK_TIMEOUT = 30.0


def load_scan_false_positive_skip_ids(state_path: Path | None) -> frozenset[str]:
    """Read canonical false-positive dispositions for this exact scan state."""
    if state_path is None:
        return frozenset()
    try:
        plan = load_plan(state_path.parent / "plan.json")
    except PLAN_LOAD_EXCEPTIONS as exc:
        logger.warning("Scan skip dispositions unavailable (plan load failed): %s", exc)
        return frozenset()
    return active_false_positive_skip_ids(plan)


def _sync_post_scan_without_policy(
    *,
    plan: dict[str, object],
    state: state_mod.StateModel,
    known_ids: set[str] | None = None,
    has_unreadable_sibling: bool = False,
) -> tuple[bool, int]:
    """Run post-scan sync steps that do not require subjective policy context."""
    return _apply_plan_reconciliation(
        plan,
        state,
        known_ids=known_ids,
        has_unreadable_sibling=has_unreadable_sibling,
    )


def _plan_path_for_runtime(runtime: Any) -> Path | None:
    """Resolve the plan file the scan reconciles, next to its state file."""
    if not runtime.state_path:
        return None
    return runtime.state_path.parent / "plan.json"


def _issue_ids_from_state_document(document: object) -> set[str] | None:
    """Extract issue ids from a raw per-language state document.

    Accepts the canonical ``work_items`` mapping and the legacy on-disk
    ``issues`` name. Keys are the ids; payloads are not validated — this is
    a read-only membership probe, not a load.

    Returns ``None`` when the document carries no issue mapping at all: such
    a document is malformed as a state, not an empty state, and the caller
    must fail closed. An issue mapping that is empty yields an empty set.
    """
    if not isinstance(document, dict):
        return None
    items = document.get("work_items")
    if not isinstance(items, dict):
        items = document.get("issues")
    if not isinstance(items, dict):
        return None
    return {fid for fid in items if isinstance(fid, str) and fid}


def _collect_known_issue_ids(
    state_path: Path | None,
    state: state_mod.StateModel,
) -> tuple[set[str] | None, bool]:
    """Collect the issue-id union across the scanned state and sibling states.

    State is partitioned per language (``state-{lang}.json``) while the plan
    is language-agnostic, so reconciliation may declare an id dead only when
    no language state knows it. Sibling files next to ``state_path`` are
    parsed as raw JSON — never ``load_state``, which repairs, quarantines,
    and writes.

    Returns ``(known_ids, has_unreadable_sibling)``. ``known_ids`` is
    ``None`` when the runtime has no state path, leaving reconciliation
    single-state. An unreadable or malformed sibling fails closed: every id
    absent from the scanned state may belong to it.
    """
    if state_path is None:
        return None, False
    items = work_items_of(state) or coerce_mapping(state.get("issues"))
    known_ids = {fid for fid in items if isinstance(fid, str) and fid}
    has_unreadable_sibling = False
    for sibling in sorted(state_path.parent.glob("state-*.json")):
        if sibling.name == state_path.name:
            continue
        try:
            document = json.loads(sibling.read_text(encoding="utf-8"))
        except JSON_PARSE_EXCEPTIONS as exc:
            logger.warning(
                "Plan reconciliation: sibling state %s is unreadable (%s); "
                "issue ids absent from the scanned state are treated as "
                "possibly alive this scan.",
                sibling.name,
                exc,
            )
            has_unreadable_sibling = True
            continue
        sibling_ids = _issue_ids_from_state_document(document)
        if sibling_ids is None:
            logger.warning(
                "Plan reconciliation: sibling state %s is not a usable state "
                "document; issue ids absent from the scanned state are "
                "treated as possibly alive this scan.",
                sibling.name,
            )
            has_unreadable_sibling = True
            continue
        known_ids |= sibling_ids
    return known_ids, has_unreadable_sibling


def reconcile_plan_post_scan(
    runtime: Any, *, persist_state: Callable[[], None] | None = None
) -> None:
    """Reconcile plan queue metadata and stale subjective review dimensions.

    The whole plan read-modify-write runs under :func:`plan_lock`. The scan
    reaches this point holding the *state* lock (it runs inside
    ``mutate_state``), so an unlocked ``load_plan``/``save_plan`` here raced
    every concurrent ``skip``/``exclude``/``mutate_plan`` writer: whichever
    wrote last silently dropped the other's work. The lock order is
    state -> plan, matching ``mutate_state_and_plan``.
    """
    plan_path = _plan_path_for_runtime(runtime)
    try:
        with plan_lock(plan_path, timeout=_PLAN_LOCK_TIMEOUT):
            _reconcile_plan_post_scan_locked(
                runtime,
                plan_path=plan_path,
                persist_state=persist_state,
            )
    except TimeoutError as exc:
        raise CommandError(
            "Could not reconcile the plan: another amussis command holds its "
            f"lock ({exc}). Retry once that command finishes.",
            exit_code=EXIT_FAILURE,
        ) from exc


def _reconcile_plan_post_scan_locked(
    runtime: Any,
    *,
    plan_path: Path | None,
    persist_state: Callable[[], None] | None,
) -> None:
    """Body of :func:`reconcile_plan_post_scan`; the plan lock is already held."""
    try:
        plan = load_plan(plan_path)
    except PLAN_LOAD_EXCEPTIONS as exc:
        logger.warning("Plan reconciliation skipped (load failed): %s", exc)
        # Nothing was reconciled, so the state the scan already saved is final.
        return

    phase_before = current_lifecycle_phase(plan)

    force_rescan = getattr(runtime, "force_rescan", False)
    rescan_reset_count = _reset_cycle_for_force_rescan(plan) if force_rescan else 0
    dirty = rescan_reset_count > 0
    if force_rescan and phase_before == "plan":
        old_postflight_scan_count = None
        refresh_state = plan.get("refresh_state")
        if isinstance(refresh_state, dict):
            old_postflight_scan_count = refresh_state.get(
                "postflight_scan_completed_at_scan_count"
            )
        if carry_forward_subjective_review(
            plan,
            old_postflight_scan_count=old_postflight_scan_count,
            new_scan_count=int(runtime.state.get("scan_count", 0) or 0),
        ):
            dirty = True
    statuses_before = {
        fid: issue.get("status")
        for fid, issue in (
            work_items_of(runtime.state) or coerce_mapping(runtime.state.get("issues"))
        ).items()
    }
    known_ids, has_unreadable_sibling = _collect_known_issue_ids(
        runtime.state_path, runtime.state
    )
    post_scan_changed, resurfaced_count = _sync_post_scan_without_policy(
        plan=plan,
        state=runtime.state,
        known_ids=known_ids,
        has_unreadable_sibling=has_unreadable_sibling,
    )
    dirty = post_scan_changed or dirty
    statuses_after = {
        fid: issue.get("status")
        for fid, issue in (
            work_items_of(runtime.state) or coerce_mapping(runtime.state.get("issues"))
        ).items()
    }
    if statuses_after != statuses_before:
        recompute_stats(
            runtime.state,
            scan_path=runtime.state.get("scan_path"),
            subjective_integrity_target=target_strict_score_from_config(runtime.config),
        )
        refresh_scan_history_scores(runtime.state)
        # Persist the status sync before the plan is written: a failed plan save
        # must not leave a plan that describes a state the file does not hold.
        # No status change means nothing changed since the scan's own save, so
        # there is nothing to write here.
        if persist_state is not None:
            persist_state()

    boundary_crossed = live_planned_queue_empty(plan) or force_rescan
    result: ReconcileResult | None = None
    if boundary_crossed:
        result = reconcile_plan(
            plan,
            runtime.state,
            target_strict=target_strict_score_from_config(runtime.config),
            force_rescan=force_rescan,
            defer_if_subjective_queued=True,
            known_ids=known_ids,
            has_unreadable_sibling=has_unreadable_sibling,
        )
        dirty = result.dirty or dirty

    if force_rescan:
        if _refresh_plan_start_baseline(plan, runtime.state):
            append_log_entry(plan, "seed_start_scores", actor="system", detail={})
            dirty = True
    elif _sync_plan_start_scores_and_log(plan, runtime.state):
        dirty = True
    postflight_changed = _sync_postflight_scan_completion_and_log(plan, runtime.state)
    if postflight_changed:
        dirty = True

    save_succeeded = False
    if dirty:
        try:
            save_plan(plan, plan_path)
            save_succeeded = True
        except (*PLAN_LOAD_EXCEPTIONS, TypeError) as exc:
            logger.warning("Plan reconciliation save failed: %s", exc)
            if not isinstance(exc, OSError):
                emit_warning(f"Plan reconciliation could not be saved: {exc}")

    if save_succeeded or not dirty:
        if resurfaced_count:
            print(
                colorize(
                    f"  Plan: {resurfaced_count} skipped item(s) re-surfaced after "
                    "review period.",
                    "cyan",
                )
            )
        if result is not None:
            _display_reconcile_results(
                result,
                plan,
                mid_cycle=_is_mid_cycle_scan(plan, runtime.state) or force_rescan,
            )
            if result.lifecycle_phase_changed:
                emit_transition_message(result.lifecycle_phase)
        if rescan_reset_count:
            print(
                colorize(
                    f"  Plan: force-rescan — removed {rescan_reset_count} synthetic "
                    "item(s) and reset cycle state.",
                    "yellow",
                )
            )
        if postflight_changed:
            _append_postflight_scan_progression(
                runtime.state,
                phase_before=phase_before,
                phase_after=current_lifecycle_phase(plan),
            )

        if (
            boundary_crossed
            and result is not None
            and result.checkpoint_plan_start is not None
        ):
            try:
                last_cp_ts = last_plan_checkpoint_timestamp()
                cp_resolved, cp_skipped = execution_log_ids_since(plan, last_cp_ts)
                cp_exec_summary = count_log_activity_since(plan, last_cp_ts)
                append_progression_event(
                    build_plan_checkpoint_event(
                        runtime.state,
                        plan,
                        phase_before=phase_before,
                        phase_after=current_lifecycle_phase(plan),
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
                logger.warning("Failed to append plan_checkpoint progression event", exc_info=True)

        try:
            prev_last_scan = getattr(runtime, "prev_last_scan", None)
            execution_summary = count_log_activity_since(plan, prev_last_scan)
            resolved_ids, skipped_ids = execution_log_ids_since(plan, prev_last_scan)
            append_progression_event(
                build_scan_complete_event(
                    runtime.state,
                    getattr(runtime, "scan_diff", None) or {},
                    lang=runtime.lang.name if getattr(runtime, "lang", None) else None,
                    phase_before=phase_before,
                    phase_after=current_lifecycle_phase(plan),
                    execution_summary=execution_summary,
                    prev_dimension_scores=getattr(runtime, "prev_dim_scores", None),
                    resolved_ids=resolved_ids or None,
                    skipped_ids=skipped_ids or None,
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
                phase_before=phase_before,
            )
        except Exception:
            logger.warning("Failed to append entered_planning_mode progression event", exc_info=True)


__all__ = [
    "_append_postflight_scan_progression",
    "_clear_plan_start_scores_if_queue_empty",
    "_display_reconcile_results",
    "_is_mid_cycle_scan",
    "_mark_postflight_scan_completed_if_ready",
    "_refresh_plan_start_baseline",
    "_reconcile_plan_post_scan_locked",
    "_reset_cycle_for_force_rescan",
    "_seed_plan_start_scores",
    "_sync_plan_start_scores_and_log",
    "_sync_post_scan_without_policy",
    "_sync_postflight_scan_completion_and_log",
    "reconcile_plan_after_scan",
    "reconcile_plan_post_scan",
]
