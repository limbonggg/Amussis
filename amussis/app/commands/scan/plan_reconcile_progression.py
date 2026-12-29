"""Plan progression reporting for scan reconciliation.

The reconciliation mutations live in
:mod:`amussis.engine._plan.sync.post_scan`; this module only renders the
engine outcome and appends the postflight progression event.
"""

from __future__ import annotations

import logging
from pathlib import Path

from amussis import state as state_mod
from amussis.base.coercions import coerce_mapping
from amussis.base.output.terminal import colorize
from amussis.state_ops import (
    append_progression_event,
    build_postflight_scan_event,
)
from amussis.engine.plan_ops import (
    ReconcileResult,
    collect_known_issue_ids,
    lifecycle_scan_count,
)
from amussis.engine.plan_triage import is_mid_cycle
from amussis.engine.work_queue import queue_boundary_ready

logger = logging.getLogger(__name__)


def _print_score_checkpoint(result: ReconcileResult) -> None:
    if not (result.communicate_score and result.communicate_score.auto_resolved):
        return
    strict = coerce_mapping(result.checkpoint_plan_start).get("strict")
    if isinstance(strict, (int, float)):
        message = f"  Plan: score checkpoint saved (strict: {strict:.1f})."
    else:
        message = "  Plan: score checkpoint saved."
    print(colorize(message, "dim"))


def _print_subjective_reconcile(result: ReconcileResult) -> None:
    subjective = result.subjective
    if not subjective:
        return
    if subjective.resurfaced:
        print(
            colorize(
                f"  Plan: {len(subjective.resurfaced)} skipped subjective dimension(s) resurfaced — never reviewed.",
                "yellow",
            )
        )
    if subjective.pruned:
        print(
            colorize(
                f"  Plan: {len(subjective.pruned)} refreshed subjective dimension(s) removed from queue.",
                "cyan",
            )
        )
    if subjective.injected:
        print(
            colorize(
                f"  Plan: {len(subjective.injected)} subjective dimension(s) queued for review.",
                "cyan",
            )
        )


def _should_print_mid_cycle_skip(
    result: ReconcileResult, mid_cycle: bool
) -> bool:
    return mid_cycle and not result.auto_cluster_changes


def _should_print_create_plan(result: ReconcileResult) -> bool:
    return bool(result.create_plan and result.create_plan.injected)


def _is_triage_recommended(result: ReconcileResult, plan: dict) -> bool:
    triage = result.triage
    return bool(
        triage
        and triage.deferred
        and coerce_mapping(plan.get("epic_triage_meta")).get("triage_recommended")
    )


def _should_print_triage_injected(result: ReconcileResult) -> bool:
    return bool(result.triage and result.triage.injected)


def _print_plan_reconcile_messages(
    result: ReconcileResult,
    plan: dict,
    *,
    mid_cycle: bool,
) -> None:
    if _should_print_mid_cycle_skip(result, mid_cycle):
        print(
            colorize(
                "  Plan: mid-cycle scan — skipping cluster regeneration to preserve queue state.",
                "dim",
            )
        )
    if _should_print_create_plan(result):
        print(
            colorize(
                "  Plan: reviews complete — create the execution plan next.",
                "cyan",
            )
        )
    if _is_triage_recommended(result, plan):
        print(
            colorize(
                "  Plan: review work items changed — triage recommended after current work.",
                "dim",
            )
        )
    if _should_print_triage_injected(result):
        print(
            colorize(
                "  Plan: planning mode needed — review work items changed since last triage.",
                "cyan",
            )
        )


def _reconcile_effect_summaries(result: ReconcileResult) -> list[str]:
    effects: list[str] = []
    if result.auto_cluster_changes:
        effects.append(f"auto-cluster changes: {result.auto_cluster_changes}")
    if result.queue_entries_pruned:
        effects.append(
            f"pruned: {len(result.queue_entries_pruned)} stale queue entry(ies)"
        )
    if result.phase_cleanup_pruned:
        effects.append(
            f"phase-cleanup pruned: {len(result.phase_cleanup_pruned)}"
        )
    if result.workflow_injected_ids:
        effects.append(
            f"workflow items injected: {len(result.workflow_injected_ids)}"
        )
    if result.protected_triage_flipped:
        effects.append(
            f"protected triage items flipped: {len(result.protected_triage_flipped)}"
        )
    return effects


def _print_reconcile_effects(result: ReconcileResult) -> None:
    effects = _reconcile_effect_summaries(result)
    if effects:
        print(colorize(f"  Plan: reconcile — {', '.join(effects)}.", "cyan"))


def _display_reconcile_results(
    result: ReconcileResult,
    plan: dict,
    *,
    mid_cycle: bool,
) -> None:
    _print_score_checkpoint(result)
    _print_subjective_reconcile(result)
    _print_plan_reconcile_messages(result, plan, mid_cycle=mid_cycle)
    _print_reconcile_effects(result)


def _append_postflight_scan_progression(
    state: state_mod.StateModel,
    *,
    phase_before: str | None = None,
    phase_after: str,
) -> None:
    """Append the ``postflight_scan_completed`` progression event."""
    # Folded dialect: the event marker mirrors the plan marker.
    scan_count = lifecycle_scan_count(state)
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


def _is_mid_cycle_scan(
    plan: dict[str, object],
    state: state_mod.StateModel,
    state_path: Path | str | None = None,
) -> bool:
    """Return True when a plan cycle is active and served queue work remains.

    Queued ids the snapshot cannot serve (fixed, suppressed, or out of
    scope in *state*) do not claim a mid-cycle skip: the verdict is the
    shared boundary predicate the scan peek uses, with readable sibling
    state ids (and the fail-closed unreadable-sibling flag) collected
    from *state_path* when available.
    """
    if not is_mid_cycle(plan):
        return False
    known_ids, unreadable_sibling = collect_known_issue_ids(
        Path(state_path) if state_path else None, state
    )
    return not queue_boundary_ready(
        state,
        plan,
        other_state_ids=known_ids,
        has_unreadable_sibling=unreadable_sibling,
    )
