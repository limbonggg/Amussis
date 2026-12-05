"""Scan preflight guard: warn and gate scan when queue has unfinished items."""

from __future__ import annotations

import argparse
import logging

from amussis import state as state_mod
from amussis.app.commands.helpers.attestation import validate_attestation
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
from amussis.engine.plan_state import WORKFLOW_RUN_SCAN_ID
from amussis.engine.plan_ops import current_lifecycle_phase
from amussis.engine.plan_ops import live_planned_queue_empty
from amussis.state_compat import (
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
                result=result, reason=reason,
                queue_count=queue_count, phase_before=phase,
                phase_after=phase,
            )
        )
    except Exception:
        _logger.warning("Failed to append scan_preflight progression event", exc_info=True)


def scan_queue_preflight(args: argparse.Namespace) -> None:
    """Warn and gate scan when queue has unfinished items."""
    if getattr(args, "force_rescan", False):
        attest = getattr(args, "attest", None) or ""
        if not validate_attestation(attest, required_phrases=("i understand",)):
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

    if getattr(args, "profile", None) == "ci":
        return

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
        return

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
        return
    if (
        mode is ScoreDisplayMode.PHASE_TRANSITION
        and breakdown.queue_total == 1
        and breakdown.workflow == 1
        and _only_run_scan_workflow_remaining(state, plan, context=ctx)
    ):
        _log_preflight(plan, "allowed", "only workflow::run-scan remaining", 1)
        return
    nothing_actionable = (
        breakdown.objective_backlog == 0
        and breakdown.subjective == 0
        and breakdown.workflow == 0
    )
    if live_planned_queue_empty(plan) and nothing_actionable:
        _log_preflight(plan, "allowed", "live planned queue empty", 0)
        return
    try:
        snapshot_queue_empty = len(ctx.snapshot.execution_items) == 0
    except Exception as exc:
        # A snapshot that cannot be read is reduced coverage, not a licence to
        # allow the scan: without the probe the queue cannot be shown empty, so
        # the gate falls through to its conservative blocked verdict.
        _logger.debug(
            "scan preflight snapshot queue probe degraded: %s", exc, exc_info=True
        )
        snapshot_queue_empty = False
    if snapshot_queue_empty and nothing_actionable:
        _log_preflight(plan, "allowed", "snapshot execution queue empty", 0)
        return

    remaining = breakdown.queue_total
    _log_preflight(plan, "blocked", f"{remaining} item(s) remaining", remaining)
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
