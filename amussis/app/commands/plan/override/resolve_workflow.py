"""Workflow-item resolution logic for `plan resolve`."""

from __future__ import annotations

import argparse
import logging
from dataclasses import dataclass, replace
from typing import Literal

from amussis import state as state_mod
from amussis.app.commands.helpers.state import state_path
from amussis.base.config import target_strict_for_state
from amussis.base.output.terminal import colorize
from amussis.engine.plan_state import (
    WORKFLOW_CREATE_PLAN_ID, PlanModel, load_plan, plan_lock, save_plan,
)
from amussis.engine.plan_ops import (
    WORKFLOW_GATE_IDS,
    append_log_entry,
    blocked_triage_stages,
    collect_known_issue_ids,
    current_lifecycle_phase,
    finalize_workflow_resolution,
    missing_triage_stages,
    reconcile_plan,
    triage_gate_stage_order,
)
from amussis.state_ops import maybe_append_entered_planning, maybe_append_execution_drain
from amussis.engine.plan_triage import has_open_review_issues
from amussis.engine.work_queue import queue_boundary_ready

from . import resolve_workflow_guard as workflow_guard
from .resolve_workflow_guard import (
    _WORKFLOW_PLAN_JUST_RESOLVED_KEY,
    _forced_scan_gate_bypass,
    _record_forced_scan_gate_override,
    _scan_gate_status,
    plan_with_preview_fallback,
    prepare_resolution_targets,
)
from .resolve_workflow_messages import (
    STAGE_COACHING,
    StageCoaching,
    _print_scan_gate_block,
    _print_stage_coaching,
    _print_stage_prompt_guidance,
    _print_triage_gate_block,
)
from ..save_transaction import PlanSaveTransaction

_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class WorkflowResolveOutcome:
    """Result of the synthetic half of ``plan resolve``.

    ``save_transaction`` is the invocation's rotation ledger whenever this
    call saved the plan. ``cmd_plan_resolve`` hands it to ``cmd_resolve`` so
    the real-half living-plan save joins the same transaction instead of
    rotating ``plan.json.bak`` over the workflow intermediate.
    """

    status: Literal["handled", "blocked", "fall_through"]
    remaining_patterns: list[str]
    save_transaction: PlanSaveTransaction | None = None


def _handle_missing_triage_stages(
    plan: PlanModel,
    *,
    gated_ids: list[str],
    note: str | None,
    force: bool,
) -> WorkflowResolveOutcome | None:
    missing = missing_triage_stages(plan)
    if not missing:
        return None
    if force:
        if not note or not note.strip():
            print(
                colorize(
                    "  --force-resolve still requires a non-empty --note explaining "
                    "why you're skipping triage.",
                    "red",
                )
            )
            return WorkflowResolveOutcome(status="blocked", remaining_patterns=[])
        return None

    stage_order = triage_gate_stage_order()
    next_stage = next((stage for stage in stage_order if stage in missing), "observe")
    _print_triage_gate_block(gated_ids, missing=missing, next_stage=next_stage)
    return WorkflowResolveOutcome(status="blocked", remaining_patterns=[])


def _apply_force_skip(
    plan: PlanModel,
    synthetic_ids: list[str],
    *,
    note: str | None,
    force: bool,
    emit: bool = True,
) -> bool:
    if not force:
        return False
    gated_ids = [sid for sid in synthetic_ids if sid in WORKFLOW_GATE_IDS]
    if not gated_ids:
        return False
    missing = missing_triage_stages(plan)
    if not missing:
        return False
    if emit:
        print(
            colorize(
                "  WARNING: Skipping triage requirement — this is logged.", "yellow"
            )
        )
    append_log_entry(
        plan,
        "workflow_force_skip",
        issue_ids=gated_ids,
        actor="user",
        note=note,
        detail={"forced": True, "missing_stages": sorted(missing)},
    )
    return True


def _handle_scan_gate(
    args: argparse.Namespace,
    plan: PlanModel,
    *,
    gated_ids: list[str],
    force: bool,
    state: dict | None = None,
) -> WorkflowResolveOutcome | None:
    status = _scan_gate_status(args, plan, state=state)
    if status is None:
        return None
    scan_ran, scan_count_at_start, current_scan_count = status
    scan_skipped = plan.get("scan_gate_skipped", False)
    if scan_ran or scan_skipped or force:
        return None

    _print_scan_gate_block(
        gated_ids,
        scan_count_at_start=scan_count_at_start,
        current_scan_count=current_scan_count,
    )
    return WorkflowResolveOutcome(status="blocked", remaining_patterns=[])


def _reconcile_if_queue_drained(
    args: argparse.Namespace,
    plan: PlanModel,
    *,
    synthetic_ids: list[str],
    phase_before: str | None,
    save: PlanSaveTransaction,
) -> None:
    """Advance postflight when resolving a workflow item drains the live queue."""
    resolved_state_path = state_path(args)
    state_data = state_mod.load_state(resolved_state_path)
    known_ids, unreadable_sibling = collect_known_issue_ids(
        resolved_state_path, state_data
    )
    if not queue_boundary_ready(
        state_data, plan, other_state_ids=known_ids, has_unreadable_sibling=unreadable_sibling
    ):
        return
    if WORKFLOW_CREATE_PLAN_ID in synthetic_ids and has_open_review_issues(
        state=state_data, plan=plan
    ):
        plan.setdefault("refresh_state", {})[_WORKFLOW_PLAN_JUST_RESOLVED_KEY] = True
    reconcile_plan(
        plan,
        state_data,
        target_strict=target_strict_for_state(state_data, config=getattr(getattr(args, "runtime", None), "config", None)),
    )
    save(plan)
    try:
        maybe_append_execution_drain(
            state_data,
            plan,
            trigger_action="workflow_resolve",
            issue_ids=synthetic_ids,
            phase_before=phase_before,
            source_command="plan resolve",
        )
        maybe_append_entered_planning(
            state_data,
            plan,
            source_command="plan resolve",
            trigger_action="workflow_resolve",
            issue_ids=synthetic_ids,
            phase_before=phase_before,
        )
    except Exception:
        _logger.warning(
            "Failed to append progression event after workflow resolve", exc_info=True
        )


def resolve_workflow_patterns(
    args: argparse.Namespace,
    *,
    synthetic_ids: list[str],
    real_patterns: list[str],
    note: str | None,
    state: dict | None = None,
    real_args: argparse.Namespace | None = None,
) -> WorkflowResolveOutcome:
    """Resolve synthetic workflow IDs and return whether normal resolution should continue.

    The returned outcome carries this invocation's rotation ledger so the
    caller can join later saves to it (``plan resolve`` passes it on to the
    real-half living-plan save, keeping ``.bak`` at the pre-invocation
    document).
    """
    if not synthetic_ids:
        return WorkflowResolveOutcome(
            status="fall_through", remaining_patterns=real_patterns
        )

    requested_synthetic_ids = list(synthetic_ids)
    # A rejected target must not create the state directory just to lock it.
    plan = plan_with_preview_fallback(args, load_plan(read_only=True))
    expanded_ids = prepare_resolution_targets(
        args, plan, requested_synthetic_ids, real_patterns,
        state=state, note=note, real_args=real_args,
    )
    force = getattr(args, "force_resolve", False)
    blocked = _workflow_blocker_outcome(args, plan, expanded_ids, note=note, force=force)
    if blocked is not None:
        return blocked
    save_once = PlanSaveTransaction(save_plan)
    with plan_lock():
        outcome = _resolve_workflow_patterns_locked(
            args,
            synthetic_patterns=requested_synthetic_ids,
            real_patterns=real_patterns,
            note=note,
            state=state,
            real_args=real_args,
            save_transaction=save_once,
        )
    if outcome.status == "blocked":
        return outcome
    return replace(outcome, save_transaction=save_once)


def _blocked_triage_outcome(
    plan: PlanModel, synthetic_ids: list[str], *, force: bool
) -> WorkflowResolveOutcome | None:
    blocked_map = blocked_triage_stages(plan)
    if force:
        return None
    for synthetic_id in synthetic_ids:
        if synthetic_id not in blocked_map:
            continue
        blocked_text = ", ".join(
            dep.replace("triage::", "") for dep in blocked_map[synthetic_id]
        )
        print(colorize(
            f"  Cannot resolve {synthetic_id} — blocked by: {blocked_text}", "red"
        ))
        print(colorize(
            "  Complete those stages first, or use --force-resolve to override.", "dim"
        ))
        return WorkflowResolveOutcome(status="blocked", remaining_patterns=[])
    return None


def _run_workflow_gates(
    args: argparse.Namespace,
    plan: PlanModel,
    gated_ids: list[str],
    note: str | None,
    force: bool,
    *,
    state: dict | None = None,
) -> WorkflowResolveOutcome | None:
    blocked = _handle_missing_triage_stages(
        plan, gated_ids=gated_ids, note=note, force=force
    )
    if blocked is not None:
        return blocked
    return _handle_scan_gate(
        args, plan, gated_ids=gated_ids, force=force, state=state
    )


def _workflow_blocker_outcome(
    args: argparse.Namespace,
    plan: PlanModel,
    synthetic_ids: list[str],
    note: str | None,
    force: bool,
    *,
    state: dict | None = None,
) -> WorkflowResolveOutcome | None:
    blocked = _blocked_triage_outcome(plan, synthetic_ids, force=force)
    if blocked is not None:
        return blocked
    gated_ids = [sid for sid in synthetic_ids if sid in WORKFLOW_GATE_IDS]
    if not gated_ids:
        return None
    return _run_workflow_gates(args, plan, gated_ids, note, force, state=state)


def _resolve_workflow_patterns_locked(
    args: argparse.Namespace,
    *,
    synthetic_patterns: list[str],
    real_patterns: list[str],
    note: str | None,
    state: dict | None = None,
    real_args: argparse.Namespace | None = None,
    save_transaction: PlanSaveTransaction | None = None,
) -> WorkflowResolveOutcome:
    plan = plan_with_preview_fallback(args, load_plan(read_only=True))
    locked_state = (
        state if isinstance(state, dict)
        else workflow_guard.load_state_preview(state_path(args))
    )
    synthetic_ids = prepare_resolution_targets(
        args, plan, synthetic_patterns, real_patterns,
        state=locked_state, note=note, real_args=real_args,
    )
    force = getattr(args, "force_resolve", False)
    blocked = _workflow_blocker_outcome(
        args, plan, synthetic_ids, note=note, force=force, state=locked_state
    )
    if blocked is not None:
        return blocked
    scan_bypass = _forced_scan_gate_bypass(
        args, plan, synthetic_ids, force=force, state=locked_state
    )
    _apply_force_skip(plan, synthetic_ids, note=note, force=force)
    if scan_bypass is not None:
        _record_forced_scan_gate_override(
            plan, scan_bypass, note=note, append=append_log_entry
        )
    save_once = save_transaction or PlanSaveTransaction(save_plan)
    phase_before = current_lifecycle_phase(plan)
    step_messages = finalize_workflow_resolution(plan, synthetic_ids, note)
    for message in step_messages:
        print(colorize(message, "green"))
    save_once(plan)
    for synthetic_id in synthetic_ids:
        print(colorize(f"  Resolved: {synthetic_id}", "green"))
    _reconcile_if_queue_drained(
        args,
        plan,
        synthetic_ids=synthetic_ids,
        phase_before=phase_before,
        save=save_once,
    )
    if not real_patterns:
        return WorkflowResolveOutcome(status="handled", remaining_patterns=[])
    return WorkflowResolveOutcome(
        status="fall_through", remaining_patterns=real_patterns
    )


__all__ = ["WorkflowResolveOutcome", "resolve_workflow_patterns"]
