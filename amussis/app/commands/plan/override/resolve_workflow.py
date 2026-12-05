"""Workflow-item resolution logic for `plan resolve`."""

from __future__ import annotations

import argparse
import fnmatch
import logging
from dataclasses import dataclass, replace
from typing import Literal

from amussis.engine.plan_state import PlanModel
from amussis import state as state_mod
from amussis.app.commands.helpers.state import state_path
from amussis.app.commands.helpers.transition_messages import emit_transition_message
from amussis.engine.plan_state import cluster_issue_ids
from amussis.engine.plan_triage import (
    has_open_review_issues,
)
from amussis.engine.plan_triage import (
    has_triage_in_queue,
    inject_triage_stages,
)
from amussis.base.config import target_strict_for_state
from amussis.base.exception_sets import UsageError
from amussis.base.output.terminal import colorize
from amussis.engine.plan_state import (
    WORKFLOW_CREATE_PLAN_ID,
    WORKFLOW_SCORE_CHECKPOINT_ID,
)
from amussis.engine.plan_ops import (
    current_lifecycle_phase,
)
from amussis.engine.plan_ops import live_planned_queue_empty, reconcile_plan
from amussis.state_compat import (
    maybe_append_entered_planning,
    maybe_append_execution_drain,
)
from amussis.engine.plan_ops import (
    append_log_entry,
    auto_complete_steps,
    purge_ids,
)
from amussis.engine.plan_state import (
    load_plan,
    plan_lock,
    save_plan,
)
from amussis.engine.plan_triage import (
    TRIAGE_PREFIX,
    TRIAGE_STAGE_NAMES,
    confirmed_triage_stage_names,
    recorded_unconfirmed_triage_stage_names,
    triage_manual_stage_command,
    triage_stage_prompt_command,
)

from .resolve_helpers import blocked_triage_stages, preflight_real_patterns
from ..save_transaction import PlanSaveTransaction
from amussis.base.coercions import coerce_mapping, coerce_sequence

_logger = logging.getLogger(__name__)

WORKFLOW_GATE_IDS = frozenset({WORKFLOW_SCORE_CHECKPOINT_ID, WORKFLOW_CREATE_PLAN_ID})
_WORKFLOW_PLAN_JUST_RESOLVED_KEY = "workflow_plan_just_resolved"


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


@dataclass(frozen=True)
class StageCoaching:
    headline: str
    details: tuple[str, ...] = ()
    commands: tuple[str, ...] = ()
    footer: tuple[str, ...] = ()


# Workflow-gate stages: the full vocabulary minus ``sense-check`` (which is
# confirmed inside the stage flow rather than blocking these gates). Names
# come from the single owner; the tuple order is the canonical order.
_TRIAGE_GATE_REQUIRED_STAGES: tuple[str, ...] = tuple(
    name for name in TRIAGE_STAGE_NAMES if name != "sense-check"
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
        footer=("  The report must be 100+ chars describing what you found.",),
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


def _resolve_required_triage_stages() -> set[str]:
    """Stages that must be confirmed before workflow items may resolve."""
    return set(_TRIAGE_GATE_REQUIRED_STAGES)


def _triage_gate_stage_order() -> list[str]:
    """Stages scanned first when picking the next coaching target.

    ``strategize`` is excluded because the gate starts coaching at ``observe``;
    ``sense-check`` is confirmed inside the stage flow, not at the gate.
    """
    return [
        name
        for name in TRIAGE_STAGE_NAMES
        if name not in {"strategize", "sense-check"}
    ]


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


def _resolve_missing_triage_stages(plan: PlanModel) -> set[str]:
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    if meta.get("last_completed_at"):
        return set()
    confirmed_stages = confirmed_triage_stage_names(meta)
    required_stages = _resolve_required_triage_stages()
    return required_stages - confirmed_stages


def _ensure_triage_queue(plan: PlanModel, save: PlanSaveTransaction) -> None:
    if has_triage_in_queue(plan):
        return
    inject_triage_stages(plan)
    meta = coerce_mapping(plan.get("epic_triage_meta"))
    meta["triage_stages"] = coerce_mapping(meta.get("triage_stages"))
    plan["epic_triage_meta"] = meta
    save(plan)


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
    print(
        colorize(
            f"  Manual fallback: {triage_manual_stage_command(next_stage)}",
            "dim",
        )
    )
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
) -> WorkflowResolveOutcome | None:
    missing = _resolve_missing_triage_stages(plan)
    if not missing:
        return None
    if force:
        if not note or len(note.strip()) < 50:
            print(
                colorize(
                    "  --force-resolve still requires --note (min 50 chars) explaining "
                    "why you're skipping triage.",
                    "red",
                )
            )
            return WorkflowResolveOutcome(status="blocked", remaining_patterns=[])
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
        return None

    _ensure_triage_queue(plan, save)
    stage_order = _triage_gate_stage_order()
    next_stage = next((stage for stage in stage_order if stage in missing), "observe")
    _print_triage_gate_block(gated_ids, missing=missing, next_stage=next_stage)
    _log_workflow_blocked(
        plan,
        gated_ids=gated_ids,
        note=note,
        missing=missing,
        next_stage=next_stage,
        save=save,
    )
    return WorkflowResolveOutcome(status="blocked", remaining_patterns=[])


def _scan_gate_status(
    args: argparse.Namespace, plan: PlanModel
) -> tuple[bool, int, int] | None:
    scan_count_at_start = plan.get("scan_count_at_plan_start")
    if scan_count_at_start is None:
        return None
    resolved_state_path = state_path(args)
    state_data = state_mod.load_state(resolved_state_path)
    current_scan_count = int(state_data.get("scan_count", 0) or 0)
    scan_ran = current_scan_count > scan_count_at_start
    return scan_ran, int(scan_count_at_start), current_scan_count


def _print_scan_gate_block(
    gated_ids: list[str],
    *,
    scan_count_at_start: int,
    current_scan_count: int,
) -> None:
    for workflow_id in gated_ids:
        print(
            colorize(
                f"  Cannot resolve {workflow_id} — no scan has run this cycle.",
                "red",
            )
        )
    print()
    print(
        colorize(
            "  You must run a scan before resolving workflow items:",
            "yellow",
        )
    )
    print(colorize("    amussis scan", "dim"))
    print()
    print(
        colorize(
            f"  Scans at cycle start: {scan_count_at_start}  "
            f"Current: {current_scan_count}",
            "dim",
        )
    )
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
) -> WorkflowResolveOutcome | None:
    status = _scan_gate_status(args, plan)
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
    return WorkflowResolveOutcome(status="blocked", remaining_patterns=[])


def _finalize_workflow_resolution(
    plan: PlanModel,
    *,
    synthetic_ids: list[str],
    note: str | None,
    save: PlanSaveTransaction,
) -> None:
    purge_ids(plan, synthetic_ids)
    step_messages = auto_complete_steps(plan)
    for message in step_messages:
        print(colorize(message, "green"))
    append_log_entry(plan, "done", issue_ids=synthetic_ids, actor="user", note=note)
    save(plan)
    for synthetic_id in synthetic_ids:
        print(colorize(f"  Resolved: {synthetic_id}", "green"))


def _reconcile_if_queue_drained(
    args: argparse.Namespace,
    plan: PlanModel,
    *,
    synthetic_ids: list[str],
    phase_before: str | None,
    save: PlanSaveTransaction,
) -> None:
    """Advance postflight when resolving a workflow item drains the live queue."""
    if not live_planned_queue_empty(plan):
        return
    resolved_state_path = state_path(args)
    state_data = state_mod.load_state(resolved_state_path)
    if WORKFLOW_CREATE_PLAN_ID in synthetic_ids and has_open_review_issues(
        state=state_data, plan=plan
    ):
        plan.setdefault("refresh_state", {})[_WORKFLOW_PLAN_JUST_RESOLVED_KEY] = True
    result = reconcile_plan(
        plan,
        state_data,
        target_strict=target_strict_for_state(state_data),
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
    if result.lifecycle_phase_changed:
        emit_transition_message(result.lifecycle_phase)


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
        return WorkflowResolveOutcome(
            status="fall_through", remaining_patterns=real_patterns
        )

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

def _resolvable_synthetic_ids(plan: PlanModel) -> set[str]:
    """Return the synthetic ids the plan still treats as live work.

    Membership mirrors the places ``purge_ids`` can actually remove an id —
    ``queue_order``, ``skipped``, ``promoted_ids``, and cluster
    ``issue_ids`` — plus triage stages recorded unconfirmed in
    ``epic_triage_meta`` (``blocked_triage_stages`` unions the same set). A
    synthetic-prefixed id outside this set is not plan-known, so printing
    ``Resolved:`` for it would report success for work that never existed.
    """
    resolvable = set(coerce_sequence(plan.get("queue_order")))
    resolvable.update(coerce_mapping(plan.get("skipped")))
    resolvable.update(coerce_sequence(plan.get("promoted_ids")))
    for cluster in coerce_mapping(plan.get("clusters")).values():
        resolvable.update(cluster_issue_ids(coerce_mapping(cluster)))
    resolvable.update(
        f"{TRIAGE_PREFIX}{name}"
        for name in recorded_unconfirmed_triage_stage_names(
            coerce_mapping(plan.get("epic_triage_meta"))
        )
    )
    return resolvable


def _expand_synthetic_patterns(
    synthetic_ids: list[str], resolvable: set[str]
) -> list[str]:
    """Expand glob synthetic patterns against the plan's resolvable ids.

    ``plan resolve`` advertises glob matching, and ``plan skip`` resolves the
    same ``subjective::*`` shape through ``resolve_ids_from_patterns``; the
    synthetic path must not treat the pattern as a literal id and refuse it
    as unknown. A pattern carrying glob metacharacters (``*``, ``?``, ``[``)
    expands via :mod:`fnmatch` against ``resolvable``; a pattern that matches
    nothing is bad input, named in the refusal. A literal id keeps the exact
    membership check. Expanded ids replace their pattern, deduplicated with
    first-seen order preserved, and are what downstream gate/purge/log calls
    consume.
    """
    expanded: list[str] = []
    seen: set[str] = set()
    unmatched: list[str] = []

    def _add(issue_id: str) -> None:
        if issue_id not in seen:
            seen.add(issue_id)
            expanded.append(issue_id)

    for synthetic_id in synthetic_ids:
        if any(meta in synthetic_id for meta in "*?["):
            matches = sorted(
                issue_id
                for issue_id in resolvable
                if fnmatch.fnmatch(issue_id, synthetic_id)
            )
            if not matches:
                unmatched.append(synthetic_id)
                continue
            for issue_id in matches:
                _add(issue_id)
        elif synthetic_id in resolvable:
            _add(synthetic_id)
        else:
            unmatched.append(synthetic_id)
    if unmatched:
        raise UsageError(
            f"Unknown synthetic id(s) or unmatched pattern(s): "
            f"{', '.join(unmatched)} — not in the plan queue, skipped items, "
            "promoted ids, cluster membership, or recorded unconfirmed "
            "triage stages."
        )
    return expanded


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

    resolvable = _resolvable_synthetic_ids(plan)
    synthetic_ids = _expand_synthetic_patterns(synthetic_ids, resolvable)

    blocked_map = blocked_triage_stages(plan)
    for synthetic_id in synthetic_ids:
        if synthetic_id not in blocked_map:
            continue
        blocked_text = ", ".join(
            dep.replace("triage::", "") for dep in blocked_map[synthetic_id]
        )
        print(
            colorize(
                f"  Cannot resolve {synthetic_id} — blocked by: {blocked_text}",
                "red",
            )
        )
        print(
            colorize(
                "  Complete those stages first, or use --force-resolve to override.",
                "dim",
            )
        )
        if not force:
            return WorkflowResolveOutcome(status="blocked", remaining_patterns=[])

    if real_patterns and not isinstance(state, dict):
        state = state_mod.load_state(state_path(args))
    if real_patterns:
        preflight_real_patterns(plan, real_patterns, state=state)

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
        )
        if blocked is not None:
            return blocked

    phase_before = current_lifecycle_phase(plan)
    _finalize_workflow_resolution(
        plan,
        synthetic_ids=synthetic_ids,
        note=note,
        save=save_once,
    )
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
