"""Plan progression reporting and reconciliation mutation steps for scan reconciliation."""

from __future__ import annotations

import logging

from amussis import state as state_mod
from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.output.terminal import colorize
from amussis.engine._state.progression import (
    append_progression_event,
    build_postflight_scan_event,
)
from amussis.engine._state.issue_semantics import is_synthetic_id
from amussis.engine.plan_ops import (
    ReconcileResult,
    clear_create_plan_sentinel,
    clear_score_communicated_sentinel,
    live_planned_queue_empty,
    reconcile_plan_after_scan,
)
from amussis.engine.plan_triage import is_mid_cycle

logger = logging.getLogger(__name__)

def _display_reconcile_results(
    result: ReconcileResult,
    plan: dict,
    *,
    mid_cycle: bool,
) -> None:
    if result.communicate_score and result.communicate_score.auto_resolved:
        strict = coerce_mapping(result.checkpoint_plan_start).get("strict")
        if isinstance(strict, (int, float)):
            message = f"  Plan: score checkpoint saved (strict: {strict:.1f})."
        else:
            message = "  Plan: score checkpoint saved."
        print(colorize(message, "dim"))
    subjective = result.subjective
    if subjective and subjective.resurfaced:
        print(
            colorize(
                f"  Plan: {len(subjective.resurfaced)} skipped subjective dimension(s) resurfaced — never reviewed.",
                "yellow",
            )
        )
    if subjective and subjective.pruned:
        print(
            colorize(
                f"  Plan: {len(subjective.pruned)} refreshed subjective dimension(s) removed from queue.",
                "cyan",
            )
        )
    if subjective and subjective.injected:
        print(
            colorize(
                f"  Plan: {len(subjective.injected)} subjective dimension(s) queued for review.",
                "cyan",
            )
        )
    if mid_cycle and not result.auto_cluster_changes:
        print(
            colorize(
                "  Plan: mid-cycle scan — skipping cluster regeneration to preserve queue state.",
                "dim",
            )
        )
    if result.create_plan and result.create_plan.injected:
        print(
            colorize(
                "  Plan: reviews complete — create the execution plan next.",
                "cyan",
            )
        )
    if (
        result.triage
        and result.triage.deferred
        and coerce_mapping(plan.get("epic_triage_meta")).get("triage_recommended")
    ):
        print(
            colorize(
                "  Plan: review work items changed — triage recommended after current work.",
                "dim",
            )
        )
    if result.triage and result.triage.injected:
        print(
            colorize(
                "  Plan: planning mode needed — review work items changed since last triage.",
                "cyan",
            )
        )


def _append_postflight_scan_progression(
    state: state_mod.StateModel,
    *,
    phase_before: str | None = None,
    phase_after: str,
) -> None:
    """Append the ``postflight_scan_completed`` progression event."""
    scan_count = int(state.get("scan_count", 0) or 0)
    try:
        append_progression_event(
            build_postflight_scan_event(
                scan_count_marker=scan_count,
                phase_before=phase_before,
                phase_after=phase_after,
            )
        )
    except Exception:
        logger.warning("Failed to append postflight_scan_completed progression event", exc_info=True)


def _is_mid_cycle_scan(plan: dict[str, object], state: state_mod.StateModel) -> bool:
    """Return True when a plan cycle is active and queue items remain."""
    if not is_mid_cycle(plan):
        return False
    return not live_planned_queue_empty(plan)


def _reset_cycle_for_force_rescan(plan: dict[str, object]) -> int:
    """Clear synthetic queue items when --force-rescan is used.

    Preserves ``plan_start_scores`` so that ``is_mid_cycle()`` still
    returns True — this prevents ``auto_cluster_issues()`` from running
    full cluster regeneration, which would wipe manual cluster items.

    Returns the number of synthetic items removed.  The caller reports it only
    after the plan save succeeds, so a failed write cannot claim a reset that
    was not persisted.
    """
    order: list[str] = coerce_sequence(plan.get("queue_order"))
    synthetic = [item for item in order if is_synthetic_id(item)]
    if not synthetic:
        return 0
    for item in synthetic:
        order.remove(item)
    clear_score_communicated_sentinel(plan)
    clear_create_plan_sentinel(plan)
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    if isinstance(meta, dict):
        meta.pop("triage_recommended", None)
    return len(synthetic)


def _apply_plan_reconciliation(
    plan: dict[str, object],
    state: state_mod.StateModel,
    *,
    known_ids: set[str] | None = None,
    has_unreadable_sibling: bool = False,
) -> tuple[bool, int]:
    """Reconcile the plan against the scanned state.

    Returns ``(changed, resurfaced)``.  The resurface count is returned rather
    than printed: the caller reports it only after the plan save succeeds, so
    a failed write cannot announce a resurface the file never received.
    """
    if not _plan_has_user_content(plan):
        return False, 0
    recon = reconcile_plan_after_scan(
        plan,
        state,
        known_ids=known_ids,
        has_unreadable_sibling=has_unreadable_sibling,
    )
    return bool(recon.changes), len(recon.resurfaced)


def _plan_has_user_content(plan: dict[str, object]) -> bool:
    return bool(
        plan.get("queue_order")
        or plan.get("overrides")
        or plan.get("clusters")
        or plan.get("skipped")
        or plan.get("uncommitted_issues")
    )
