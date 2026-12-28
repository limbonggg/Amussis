"""Plan start-score lifecycle and postflight-scan completion for scan reconciliation."""

from __future__ import annotations

import logging

from amussis import state as state_mod
from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.exception_sets import PLAN_LOAD_EXCEPTIONS
from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.engine.plan_ops import (
    append_log_entry,
    lifecycle_scan_count,
    clear_create_plan_sentinel,
    clear_score_communicated_sentinel,
    mark_postflight_scan_completed,
)
from amussis.engine.plan_state import WORKFLOW_COMMUNICATE_SCORE_ID
from amussis.engine.plan_triage import current_unscored_ids
from amussis.engine.state_api import partial_scope_qualification
from amussis.engine.work_queue import build_deferred_disposition_item
from amussis.state_score_snapshot import (
    incomplete_scope_qualification,
    measured_score_snapshot,
)

logger = logging.getLogger(__name__)


def _baseline_qualification(state: state_mod.StateModel) -> dict[str, object]:
    """Scope qualification stamped into a frozen cycle baseline.

    A dirty scoped measurement seeds numeric baselines; without these keys
    every later frozen-baseline display (Δ from plan start, north-star
    compare) presents the scoped number as a clean cycle baseline. Readers
    tolerate the extra keys — ``get_plan_start_*`` reads by name.
    """
    qualification = incomplete_scope_qualification(
        state
    ) or partial_scope_qualification(state)
    if qualification is None:
        return {}
    return {"partial_scope": True, "scope_qualification": qualification}


def _plan_start_scores_blocked(existing: object) -> bool:
    if existing is not None and not isinstance(existing, dict):
        return True
    return isinstance(existing, dict) and bool(existing) and not existing.get("reset")


def _carry_previous_plan_start_scores(plan: dict[str, object], existing: object) -> None:
    if existing and isinstance(existing, dict) and not plan.get("previous_plan_start_scores"):
        plan["previous_plan_start_scores"] = dict(existing)


def _plan_start_score_snapshot(
    scores,
    state: state_mod.StateModel,
) -> dict[str, object]:
    return {
        "strict": scores.strict,
        "overall": scores.overall,
        "objective": scores.objective,
        "verified": scores.verified,
        **_baseline_qualification(state),
    }


def _seed_plan_start_scores(plan: dict[str, object], state: state_mod.StateModel) -> bool:
    """Set plan_start_scores when beginning a new queue cycle."""
    existing = plan.get("plan_start_scores")
    if _plan_start_scores_blocked(existing):
        return False
    scores = measured_score_snapshot(state)
    if scores.strict is None:
        return False
    _carry_previous_plan_start_scores(plan, existing)
    preserve_score_sentinel = "previous_plan_start_scores" in plan
    plan["plan_start_scores"] = _plan_start_score_snapshot(scores, state)
    if not preserve_score_sentinel:
        clear_score_communicated_sentinel(plan)
    clear_create_plan_sentinel(plan)
    plan.pop("scan_gate_skipped", None)
    # Seed the folded lifecycle count: ``scan_gate_status`` reads the
    # folded current side, so both sides speak the same dialect.
    plan["scan_count_at_plan_start"] = lifecycle_scan_count(state)
    return True


def _refresh_plan_start_baseline(
    plan: dict[str, object],
    state: state_mod.StateModel,
) -> bool:
    """Refresh the preserved cycle baseline while keeping unrelated sentinels.

    ``--force-rescan`` starts a new scan boundary while intentionally keeping
    ``plan_start_scores`` truthy so ``is_mid_cycle()`` still protects manual
    clusters. Refreshing the baseline must therefore update both the frozen
    score values and the scan-gate baseline, clear the old cycle's scan-gate
    waiver, and leave workflow sentinels such as ``previous_plan_start_scores``
    untouched.
    """
    existing = plan.get("plan_start_scores")
    if existing and not isinstance(existing, dict):
        return False
    scores = measured_score_snapshot(state)
    if scores.strict is None:
        return False
    if existing and isinstance(existing, dict) and not plan.get("previous_plan_start_scores"):
        plan["previous_plan_start_scores"] = dict(existing)
    plan["plan_start_scores"] = {
        "strict": scores.strict,
        "overall": scores.overall,
        "objective": scores.objective,
        "verified": scores.verified,
        **_baseline_qualification(state),
    }
    plan.pop("scan_gate_skipped", None)
    plan["scan_count_at_plan_start"] = lifecycle_scan_count(state)
    return True


def _clear_plan_start_scores_if_queue_empty(
    state: state_mod.StateModel, plan: dict[str, object]
) -> bool:
    """Clear plan-start score snapshot once the queue is fully drained."""
    if not plan.get("plan_start_scores"):
        return False
    if WORKFLOW_COMMUNICATE_SCORE_ID in coerce_sequence(plan.get("queue_order")):
        return False

    try:
        from amussis.app.commands.helpers.queue_progress import (
            ScoreDisplayMode,
            plan_aware_queue_breakdown,
            score_display_mode,
        )

        breakdown = plan_aware_queue_breakdown(state, plan)
        frozen_strict = coerce_mapping(plan.get("plan_start_scores")).get("strict")
        queue_empty = score_display_mode(breakdown, frozen_strict) is not ScoreDisplayMode.FROZEN
    except PLAN_LOAD_EXCEPTIONS as exc:
        log_best_effort_failure(logger, "run post-scan plan reconciliation", exc)
        return False
    if not queue_empty:
        return False
    state["_plan_start_scores_for_reveal"] = dict(
        coerce_mapping(plan["plan_start_scores"])
    )
    plan["plan_start_scores"] = {}
    clear_create_plan_sentinel(plan)
    return True


def _mark_postflight_scan_completed_if_ready(
    state: state_mod.StateModel,
    plan: dict[str, object],
) -> bool:
    """Record that the cycle's post-review scan has completed."""
    if plan.get("plan_start_scores") and current_unscored_ids(state):
        return False
    if build_deferred_disposition_item(plan) is not None:
        return False
    return mark_postflight_scan_completed(plan, scan_count=lifecycle_scan_count(state))


def _sync_plan_start_scores_and_log(
    plan: dict[str, object],
    state: state_mod.StateModel,
) -> bool:
    seeded = _seed_plan_start_scores(plan, state)
    if seeded:
        append_log_entry(plan, "seed_start_scores", actor="system", detail={})
        return True
    cleared = _clear_plan_start_scores_if_queue_empty(state, plan)
    if cleared:
        append_log_entry(plan, "clear_start_scores", actor="system", detail={})
    return cleared


def _sync_postflight_scan_completion_and_log(
    plan: dict[str, object],
    state: state_mod.StateModel,
) -> bool:
    """Mark the cycle's post-review scan complete and log it on the plan.

    This mutates the plan (and its ``execution_log``), so it runs before the
    save.  The ``postflight_scan_completed`` progression event is appended
    separately by :func:`_append_postflight_scan_progression`, after the save
    succeeds, so a failed write cannot record a transition the plan never
    received.
    """
    changed = _mark_postflight_scan_completed_if_ready(state, plan)
    if changed:
        append_log_entry(
            plan,
            "complete_postflight_scan",
            actor="system",
            detail={"scan_count": lifecycle_scan_count(state)},
        )
    return changed
