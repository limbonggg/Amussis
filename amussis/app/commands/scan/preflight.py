"""Scan preflight guard: warn and gate scan when queue has unfinished items."""

from __future__ import annotations

import logging

from amussis import state as state_mod
from amussis.app.commands.helpers.queue_progress import (
    ScoreDisplayMode,
    get_plan_start_strict,
    plan_aware_queue_breakdown,
    score_display_mode,
)
from amussis.app.commands.helpers.state import state_path
from amussis.app.commands.resolve.plan_load import warn_plan_load_degraded_once
from amussis.base.exception_sets import ScanQueueBlockedError, UsageError
from amussis.base.config import load_config
from amussis.base.output.terminal import colorize
from amussis.engine._plan.constants import WORKFLOW_RUN_SCAN_ID
from amussis.engine._plan.refresh_lifecycle import current_lifecycle_phase
from amussis.engine._plan.sync.pipeline import live_planned_queue_empty
from amussis.engine._state.progression import (
    append_progression_event,
    build_scan_preflight_event,
)
from amussis.engine._work_queue.context import resolve_plan_load_status
from amussis.engine._work_queue.context import queue_context
from amussis.engine._work_queue.core import QueueBuildOptions
from amussis.engine.planning.queue_policy import build_execution_queue

_logger = logging.getLogger(__name__)


def _only_run_scan_workflow_remaining(state: dict, plan: dict, *, context=None) -> bool:
    result = build_execution_queue(
        state,
        options=QueueBuildOptions(
            status="open",
            count=None,
            plan=plan if context is None else None,
            include_skipped=False,
            context=context,
        ),
    )
    items = result.get("items", [])
    return len(items) == 1 and items[0].get("id") == WORKFLOW_RUN_SCAN_ID


def _log_preflight(plan: dict | None, result: str, reason: str, queue_count: int) -> None:
    """Best-effort append of scan_preflight progression event."""
    try:
        phase = current_lifecycle_phase(plan) if isinstance(plan, dict) else None
        append_progression_event(
            build_scan_preflight_event(
                plan, result=result, reason=reason,
                queue_count=queue_count, phase_before=phase,
            )
        )
    except Exception:
        _logger.warning("Failed to append scan_preflight progression event", exc_info=True)


def scan_queue_preflight(args: object) -> None:
    """Warn and gate scan when queue has unfinished items."""
    # --force-rescan with valid attestation bypasses. The attestation is
    # checked BEFORE the CI bypass: `--profile ci` skips the *gate*, never the
    # attestation. The force-rescan reconciliation (plan queue reset, baseline
    # refresh) is queue-destructive and runs regardless of profile, so a CI
    # invocation is not a licence to skip the operator's acknowledgement
    # (the attestation is mandatory; see the usage contract in reference/trust.md).
    if getattr(args, "force_rescan", False):
        attest = getattr(args, "attest", None) or ""
        if "i understand" not in attest.lower():
            raise UsageError(
                '--force-rescan requires --attest "I understand this is not '
                "the intended workflow and I am intentionally skipping queue "
                'completion"'
            )
        print(
            colorize(
                "  --force-rescan: bypassing queue completion check. "
                "Queue reconciliation still runs.",
                "yellow",
            )
        )
        _log_preflight(None, "bypassed", "force-rescan with attestation", 0)
        return

    # CI profile always passes the queue gate.
    if getattr(args, "profile", None) == "ci":
        return

    # No plan = no gate (first scan, or user never uses plan). Use the same
    # plan-load contract as the work queue so degraded-plan handling stays
    # consistent across queue rendering and scan preflight.
    plan_status = resolve_plan_load_status()
    if plan_status.degraded:
        _logger.debug(
            "scan preflight plan load degraded: %s",
            plan_status.error_kind,
        )
        warn_plan_load_degraded_once(
            command_label="scan preflight",
            error_kind=plan_status.error_kind,
            behavior="Queue gating is disabled until the living plan can be loaded again.",
        )
        return
    plan = plan_status.plan
    if not isinstance(plan, dict):
        return
    if not plan.get("plan_start_scores"):
        return  # No active cycle

    # Count plan-aware remaining items.  Block scan when ANY queue items
    # remain (objective OR subjective).  Mid-cycle scans regenerate issue
    # IDs which wipes triage state and re-clusters the queue, undoing
    # prioritisation work.
    try:
        state = state_mod.load_state(state_path(args))
        ctx = queue_context(state, config=load_config(), plan=plan)
        breakdown = plan_aware_queue_breakdown(state, plan, context=ctx)
        plan_start_strict = get_plan_start_strict(plan)
        mode = score_display_mode(breakdown, plan_start_strict)
    except OSError:
        _logger.debug("scan preflight queue breakdown skipped", exc_info=True)
        return
    if mode is ScoreDisplayMode.LIVE:
        _log_preflight(plan, "allowed", "queue clear", 0)
        return  # Queue fully clear or no active cycle — scan allowed
    if (
        mode is ScoreDisplayMode.PHASE_TRANSITION
        and breakdown.queue_total == 1
        and breakdown.workflow == 1
        and _only_run_scan_workflow_remaining(state, plan, context=ctx)
    ):
        _log_preflight(plan, "allowed", "only workflow::run-scan remaining", 1)
        return
    # The breakdown may count items from queue_order that the snapshot
    # correctly filters out (stale items, subjective items from before
    # boundary-only sync).  If the snapshot shows no execution items,
    # the user has nothing actionable — allow the scan.
    #
    # "Nothing actionable" is not the same as "queue_order is empty of
    # synthetic ids": at ``review_initial`` the queue holds only
    # ``subjective::`` entries, so ``live_planned_queue_empty`` is True while
    # the state still carries open objective findings and unassessed
    # dimensions — and that review is itself the remaining work.  Measured on
    # a real first-run cycle: six consecutive ``scan`` invocations were all
    # allowed through this hatch while the banner on the same page said
    # "Score is frozen until the objective queue is clear".  The hatches must
    # therefore answer "is there anything the user can act on", not "is the
    # planned queue empty".
    nothing_actionable = (
        breakdown.objective_backlog == 0
        and breakdown.subjective == 0
        and breakdown.workflow == 0
    )
    if live_planned_queue_empty(plan) and nothing_actionable:
        _log_preflight(plan, "allowed", "live planned queue empty", 0)
        return
    # Even if live_planned_queue_empty is False (non-synthetic items in
    # queue_order), those items may be stale (not in current state).
    # If the snapshot agrees the queue is empty, allow the scan.
    try:
        if len(ctx.snapshot.execution_items) == 0 and nothing_actionable:
            _log_preflight(plan, "allowed", "snapshot execution queue empty", 0)
            return
    except Exception:
        pass  # Fall through to the normal gate

    remaining = breakdown.queue_total
    _log_preflight(plan, "blocked", f"{remaining} item(s) remaining", remaining)
    # GATE — block both FROZEN (objective work) and PHASE_TRANSITION
    # (subjective/workflow items remain)
    raise ScanQueueBlockedError(
        f"{remaining} item{'s' if remaining != 1 else ''}"
        " remaining in your queue.\n"
        "  Scanning mid-cycle regenerates issue IDs and breaks triage state.\n"
        "  Work through items with `amussis next`, then scan when clear.\n\n"
        "  To force a rescan (resets your plan-start score):\n"
        '    amussis scan --force-rescan --attest "I understand this is not '
        "the intended workflow and I am intentionally skipping queue "
        'completion"'
    )


__all__ = ["scan_queue_preflight"]
