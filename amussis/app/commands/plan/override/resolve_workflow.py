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
    WORKFLOW_CREATE_PLAN_ID, PlanModel,
    load_plan,
    plan_lock,
    save_plan,
)
from amussis.engine.plan_ops import (
    WORKFLOW_GATE_IDS,
    append_log_entry,
    blocked_triage_stages,
    collect_known_issue_ids,
    current_lifecycle_phase,
    ensure_triage_queue,
    expand_synthetic_patterns,
    finalize_workflow_resolution,
    missing_triage_stages,
    reconcile_plan,
    required_triage_stages,
    resolvable_synthetic_ids, lifecycle_scan_count, scan_gate_status,
    triage_gate_stage_order,
)
from amussis.state_ops import maybe_append_entered_planning, maybe_append_execution_drain
from amussis.engine.plan_triage import (
    TRIAGE_STAGE_NAMES,
    has_open_review_issues,
    triage_manual_stage_command,
    triage_stage_prompt_command,
)
from amussis.engine.work_queue import queue_boundary_ready

from .resolve_helpers import (
    preflight_real_patterns, print_and_capture, print_dependency_block)
from ..save_transaction import PlanSaveTransaction

_logger = logging.getLogger(__name__)

_WORKFLOW_PLAN_JUST_RESOLVED_KEY = "workflow_plan_just_resolved"


@dataclass(frozen=True)
class WorkflowResolveOutcome:
    """Synthetic-half result: expanded ids, gate facts, and the save ledger."""

    status: Literal["handled", "blocked", "fall_through"]
    remaining_patterns: list[str]
    save_transaction: PlanSaveTransaction | None = None
    resolved_ids: tuple[str, ...] = ()
    blocked_gate: str | None = None
    bypassed_gates: tuple[str, ...] = ()
    remedy: str = ""


def _blocked_outcome(gate: str, remedy: str = "") -> WorkflowResolveOutcome:
    return WorkflowResolveOutcome(
        status="blocked", remaining_patterns=[], blocked_gate=gate, remedy=remedy
    )


@dataclass(frozen=True)
class StageCoaching:
    headline: str
    details: tuple[str, ...] = ()
    commands: tuple[str, ...] = ()
    footer: tuple[str, ...] = ()


# Coaching covers every gate-required stage, in the canonical vocabulary
# order. The engine module owns which stages are required; this tuple only
# keeps the message order aligned with ``TRIAGE_STAGE_NAMES``.
_TRIAGE_GATE_REQUIRED_STAGES: tuple[str, ...] = tuple(
    name for name in TRIAGE_STAGE_NAMES if name in required_triage_stages()
)
_STAGE_COACHING_VALUES: tuple[StageCoaching, ...] = (
    StageCoaching(
        headline="  Start with the strategist briefing before issue triage.",
        details=("  Review cross-cycle history, score churn, and rework loops first:",),
        footer=("  The report must be valid strategist JSON.",),
    ),
    StageCoaching(
        headline="  You must analyze the findings before resolving this.",
        details=("  Start by examining themes, root causes, and contradictions:",),
        footer=("  The report must describe what you found.",),
    ),
    StageCoaching(
        headline="  Observe is done. Now compare against previously completed work:",
        footer=("  The report must mention recurring dimensions if any exist.",),
    ),
    StageCoaching(
        headline="  Reflect is done. Now create clusters and prioritize:",
        commands=(
            '    amussis plan cluster create <name> --description "..."',
            "    amussis plan cluster add <name> <issue-patterns>",
            '    amussis plan cluster update <name> --steps "step1" "step2"',
            "    {organize_manual_command}",
        ),
        footer=("  All manual clusters must have descriptions and action_steps.",),
    ),
    StageCoaching(
        headline="  Organize is done. Now enrich steps with detail and issue refs:",
        commands=(
            '    amussis plan cluster update <name> --update-step N --detail "sub-details"',
        ),
    ),
    StageCoaching(
        headline="  Enrich is done. Finalize the execution plan:",
    ),
)
STAGE_COACHING = dict(
    zip(_TRIAGE_GATE_REQUIRED_STAGES, _STAGE_COACHING_VALUES, strict=True)
)


def _print_stage_prompt_guidance(next_stage: str) -> None:
    if next_stage == "commit":
        print(colorize("  Finalize the execution plan:", "yellow"))
        print(colorize(f"    {triage_manual_stage_command('commit')}", "dim"))
        return
    print(colorize("  Stage workflow:", "yellow"))
    print(colorize(f"    Prompt: {triage_stage_prompt_command(next_stage)}", "dim"))
    print(colorize(f"    Ingest: {triage_manual_stage_command(next_stage)}", "dim"))


def _print_stage_coaching(next_stage: str) -> None:
    coaching = STAGE_COACHING.get(next_stage)
    if coaching is None:
        return

    print(colorize(coaching.headline, "yellow"))
    for line in coaching.details:
        print(colorize(line, "dim"))
    for command in coaching.commands:
        resolved = command.format(
            organize_manual_command=triage_manual_stage_command("organize")
        )
        print(colorize(resolved, "dim"))
    if coaching.footer:
        print()
        for line in coaching.footer:
            print(colorize(line, "dim"))


def _log_workflow_blocked(
    plan: PlanModel,
    *,
    gated_ids: list[str],
    note: str | None,
    missing: set[str],
    next_stage: str,
    save: PlanSaveTransaction,
) -> None:
    append_log_entry(
        plan,
        "workflow_blocked",
        issue_ids=gated_ids,
        actor="user",
        note=note,
        detail={"missing_stages": sorted(missing), "next_stage": next_stage},
    )
    save(plan)


def _print_triage_gate_block(
    gated_ids: list[str], *, missing: set[str], next_stage: str
) -> None:
    for workflow_id in gated_ids:
        print(colorize(f"  Cannot resolve {workflow_id} — triage not complete.", "red"))
    print()
    _print_stage_prompt_guidance(next_stage)
    print(colorize(f"  Manual fallback: {triage_manual_stage_command(next_stage)}", "dim"))
    print()
    _print_stage_coaching(next_stage)
    print()
    print(colorize(f"  Remaining stages: {', '.join(sorted(missing))}", "dim"))
    print(
        colorize(
            "  To skip triage: --force-resolve --note 'reason for skipping triage'",
            "dim",
        )
    )


def _handle_missing_triage_stages(
    plan: PlanModel,
    *,
    gated_ids: list[str],
    note: str | None,
    force: bool,
    save: PlanSaveTransaction,
    bypassed: list[str],
) -> WorkflowResolveOutcome | None:
    missing = missing_triage_stages(plan)
    if not missing:
        return None
    if force:
        if not note or not note.strip():
            missing_note = (
                "  --force-resolve still requires a non-empty --note explaining "
                "why you're skipping triage."
            )
            print(colorize(missing_note, "red"))
            return _blocked_outcome("triage", missing_note)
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
        save(plan)
        bypassed.append("triage")
        return None

    if ensure_triage_queue(plan):
        save(plan)
    stage_order = triage_gate_stage_order()
    next_stage = next((stage for stage in stage_order if stage in missing), "observe")
    remedy = print_and_capture(
        lambda: _print_triage_gate_block(gated_ids, missing=missing, next_stage=next_stage)
    )
    _log_workflow_blocked(
        plan,
        gated_ids=gated_ids,
        note=note,
        missing=missing,
        next_stage=next_stage,
        save=save,
    )
    return _blocked_outcome("triage", remedy)


def _scan_gate_status(
    args: argparse.Namespace, plan: PlanModel
) -> tuple[bool, int, int] | None:
    if plan.get("scan_count_at_plan_start") is None:
        return None
    state_data = state_mod.load_state(state_path(args))
    return scan_gate_status(plan, lifecycle_scan_count(state_data))


def _print_scan_gate_block(
    gated_ids: list[str],
    *,
    scan_count_at_start: int,
    current_scan_count: int,
) -> None:
    for workflow_id in gated_ids:
        print(colorize(f"  Cannot resolve {workflow_id} — no scan has run this cycle.", "red"))
    print()
    print(colorize("  You must run a scan before resolving workflow items:", "yellow"))
    print(colorize("    amussis scan", "dim"))
    print()
    print(colorize(f"  Scans at cycle start: {scan_count_at_start}  Current: {current_scan_count}", "dim"))
    print(
        colorize(
            "  To skip scan requirement: amussis plan scan-gate --skip "
            '--note "reason for skipping scan"',
            "dim",
        )
    )
    print(
        colorize(
            "  Or use: --force-resolve --note 'reason for skipping'",
            "dim",
        )
    )


def _handle_scan_gate(
    args: argparse.Namespace,
    plan: PlanModel,
    *,
    gated_ids: list[str],
    note: str | None,
    force: bool,
    save: PlanSaveTransaction,
    bypassed: list[str],
) -> WorkflowResolveOutcome | None:
    status = _scan_gate_status(args, plan)
    if status is None:
        return None
    scan_ran, scan_count_at_start, current_scan_count = status
    scan_skipped = plan.get("scan_gate_skipped", False)
    if scan_ran or scan_skipped:
        return None
    if force:
        bypassed.append("scan")
        return None

    remedy = print_and_capture(
        lambda: _print_scan_gate_block(
            gated_ids, scan_count_at_start=scan_count_at_start,
            current_scan_count=current_scan_count))
    append_log_entry(
        plan,
        "scan_gate_blocked",
        issue_ids=gated_ids,
        actor="user",
        note=note,
        detail={
            "scan_count_at_start": scan_count_at_start,
            "current_scan_count": current_scan_count,
        },
    )
    save(plan)
    return _blocked_outcome("scan", remedy)


def _reconcile_if_queue_drained(
    args: argparse.Namespace,
    plan: PlanModel,
    *,
    synthetic_ids: list[str],
    phase_before: str | None,
    save: PlanSaveTransaction | None = None,
) -> None:
    """Advance postflight when resolving a workflow item drains the live queue.

    Without *save* it applies the plan changes only — no write, no progression
    event — so a mixed-batch preflight can run it on a copy and guard the
    document the real half will see.
    """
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
    if save is None:
        return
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
) -> WorkflowResolveOutcome:
    """Resolve synthetic workflow IDs and return whether normal resolution should continue.

    The returned outcome carries this invocation's rotation ledger so the
    caller can join later saves to it (``plan resolve`` passes it on to the
    real-half living-plan save, keeping ``.bak`` at the pre-invocation
    document).
    """
    if not synthetic_ids:
        return WorkflowResolveOutcome("fall_through", real_patterns)

    save_once = PlanSaveTransaction(save_plan)
    with plan_lock():
        outcome = _resolve_workflow_patterns_locked(
            args,
            synthetic_ids=synthetic_ids,
            real_patterns=real_patterns,
            note=note,
            state=state,
            save_transaction=save_once,
        )
    return replace(outcome, save_transaction=save_once)

def _resolve_workflow_patterns_locked(
    args: argparse.Namespace,
    *,
    synthetic_ids: list[str],
    real_patterns: list[str],
    note: str | None,
    state: dict | None = None,
    save_transaction: PlanSaveTransaction | None = None,
) -> WorkflowResolveOutcome:
    plan = load_plan()
    force = getattr(args, "force_resolve", False)
    save_once = save_transaction or PlanSaveTransaction(save_plan)

    resolvable = resolvable_synthetic_ids(plan)
    synthetic_ids = expand_synthetic_patterns(synthetic_ids, resolvable)
    bypassed: list[str] = []

    blocked_map = blocked_triage_stages(plan)
    for synthetic_id in synthetic_ids:
        if synthetic_id not in blocked_map:
            continue
        blocked_text = ", ".join(
            dep.replace("triage::", "") for dep in blocked_map[synthetic_id]
        )
        remedy = print_and_capture(
            lambda: print_dependency_block(synthetic_id, blocked_text)
        )
        if not force:
            return _blocked_outcome("triage_dependency", remedy)
        bypassed.append("triage_dependency")

    if real_patterns and not isinstance(state, dict):
        state = state_mod.load_state(state_path(args))
    if real_patterns:
        preflight_real_patterns(
            plan, real_patterns, args, state=state, purge=synthetic_ids,
            post_commit=lambda copy: _reconcile_if_queue_drained(
                args, copy, synthetic_ids=synthetic_ids, phase_before=None))

    gated_ids = [
        synthetic_id
        for synthetic_id in synthetic_ids
        if synthetic_id in WORKFLOW_GATE_IDS
    ]
    if gated_ids:
        blocked = _handle_missing_triage_stages(
            plan,
            gated_ids=gated_ids,
            note=note,
            force=force,
            save=save_once,
            bypassed=bypassed,
        )
        if blocked is not None:
            return blocked
        blocked = _handle_scan_gate(
            args,
            plan,
            gated_ids=gated_ids,
            note=note,
            force=force,
            save=save_once,
            bypassed=bypassed,
        )
        if blocked is not None:
            return blocked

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
        return WorkflowResolveOutcome(
            status="handled",
            remaining_patterns=[],
            resolved_ids=tuple(synthetic_ids),
            bypassed_gates=tuple(dict.fromkeys(bypassed)),
        )
    return WorkflowResolveOutcome(
        status="fall_through",
        remaining_patterns=real_patterns,
        resolved_ids=tuple(synthetic_ids),
        bypassed_gates=tuple(dict.fromkeys(bypassed)),
    )


__all__ = ["WorkflowResolveOutcome", "resolve_workflow_patterns"]
