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
    plan_path_for_state_path,
    reconcile_plan_post_scan as _engine_reconcile_plan_post_scan,
)
from amussis.engine.plan_state import load_plan
from amussis.state_ops import (
    append_progression_event,
    build_measure_only_scan_event,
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
        plan = load_plan(state_path.parent / "plan.json")
    except PLAN_LOAD_EXCEPTIONS as exc:
        logger.warning("Scan skip dispositions unavailable (plan load failed): %s", exc)
        return frozenset()
    return active_false_positive_skip_ids(plan)


def reconcile_plan_post_scan(
    runtime: Any, *, persist_state: Callable[[], None] | None = None
) -> None:
    """Reconcile plan queue metadata and report the engine outcome.

    The engine holds the plan lock across load -> mutations -> save while the
    scan holds the state lock, preserving the state -> plan order.
    """
    force_rescan = bool(getattr(runtime, "force_rescan", False))
    measure_only = bool(getattr(runtime, "measure_only", False))

    def sync_cycle_meta(plan, state):
        # The measurement lane skips both lifecycle ticks: seeding/clearing
        # the plan-start baseline and marking the postflight scan complete
        # are phase transitions, not measurement. Structural reconciliation
        # (rekey/resurface/queue structure) still runs in the engine.
        if measure_only:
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

    try:
        outcome = _engine_reconcile_plan_post_scan(
            plan_path=plan_path_for_state_path(runtime.state_path),
            state=runtime.state,
            state_path=runtime.state_path,
            config=runtime.config,
            force_rescan=force_rescan,
            persist_state=persist_state,
            sync_cycle_meta=sync_cycle_meta,
            measure_only=measure_only,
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
    if outcome.save_succeeded or not outcome.dirty:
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
                mid_cycle=_is_mid_cycle_scan(plan, runtime.state) or force_rescan,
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

        if result is not None and result.checkpoint_plan_start is not None:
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
                logger.warning("Failed to append plan_checkpoint progression event", exc_info=True)

        if measure_only:
            # A measurement is not a lifecycle scan: record it under its own
            # event type so nothing downstream reads it as a phase-boundary
            # full scan, and do not announce a planning entry.
            try:
                append_progression_event(
                    build_measure_only_scan_event(
                        runtime.state,
                        getattr(runtime, "scan_diff", None) or {},
                        lang=runtime.lang.name
                        if getattr(runtime, "lang", None)
                        else None,
                        phase_before=outcome.phase_before,
                        phase_after=outcome.phase_after,
                        prev_dimension_scores=getattr(runtime, "prev_dim_scores", None),
                    )
                )
            except Exception:
                logger.warning(
                    "Failed to append measure_only_scan_completed progression event",
                    exc_info=True,
                )
        else:
            try:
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
    "reconcile_plan_post_scan",
]
