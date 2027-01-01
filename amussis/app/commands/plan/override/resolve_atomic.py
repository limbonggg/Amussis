"""Atomic mixed-batch bridge between ``plan resolve`` and ``resolve``.

Keeps the synthetic and real halves in one state+plan transaction without
creating an import cycle between the workflow and guard modules.
"""

from __future__ import annotations

import argparse
import copy
import logging
from collections.abc import Callable

from amussis.base.exception_sets import PlanGateBlockedError
from amussis.base.output.terminal import colorize
from amussis.engine.plan_ops import (
    current_lifecycle_phase,
    finalize_workflow_resolution,
)
from amussis.engine.plan_state import PlanModel
from amussis.state_ops import (
    maybe_append_entered_planning,
    maybe_append_execution_drain,
)

from . import resolve_workflow
from .resolve_workflow_guard import (
    _forced_scan_gate_bypass,
    _reconcile_plan_in_memory,
    _record_forced_scan_gate_override,
    plan_with_preview_fallback,
    prepare_resolution_targets,
)


def preflight_workflow_resolution(
    args: argparse.Namespace,
    *,
    synthetic_ids: list[str],
    real_patterns: list[str],
    note: str | None,
    state: dict | None = None,
    real_args: argparse.Namespace | None = None,
) -> list[str]:
    """Preflight a mixed batch read-only before opening the write transaction."""
    plan = plan_with_preview_fallback(
        args, resolve_workflow.load_plan(read_only=True)
    )
    expanded = prepare_resolution_targets(
        args,
        plan,
        list(synthetic_ids),
        list(real_patterns),
        state=state,
        note=note,
        real_args=real_args,
    )
    force = getattr(args, "force_resolve", False)
    blocked = resolve_workflow._workflow_blocker_outcome(
        args,
        plan,
        expanded,
        note=note,
        force=force,
        state=state if isinstance(state, dict) else None,
    )
    if blocked is not None:
        raise PlanGateBlockedError(
            "Workflow resolution was blocked; nothing was resolved."
        )
    return expanded


def make_workflow_before_real(
    args: argparse.Namespace,
    *,
    synthetic_ids: list[str],
    real_patterns: list[str],
    note: str | None,
    real_args: argparse.Namespace | None = None,
) -> Callable[[dict, PlanModel], Callable[[], None]]:
    """Build the in-transaction synthetic half for ``cmd_resolve_atomic``.

    The returned callback re-expands and revalidates both halves against the
    locked state/plan, mutates the plan in memory only, and returns a
    post-commit closure for synthetic output and progression.
    """
    requested_synthetic_ids = list(synthetic_ids)
    requested_real_patterns = list(real_patterns)

    def _before_real(state: dict, plan: PlanModel) -> Callable[[], None]:
        expanded_ids = prepare_resolution_targets(
            args,
            plan,
            requested_synthetic_ids,
            requested_real_patterns,
            state=state,
            note=note,
            real_args=real_args,
        )
        force = getattr(args, "force_resolve", False)
        blocked = resolve_workflow._workflow_blocker_outcome(
            args, plan, expanded_ids, note=note, force=force, state=state
        )
        if blocked is not None:
            raise PlanGateBlockedError(
                "Workflow resolution was blocked; nothing was resolved."
            )
        phase_before = current_lifecycle_phase(plan)
        scan_bypass = _forced_scan_gate_bypass(
            args, plan, expanded_ids, force=force, state=state
        )
        force_skip_warned = resolve_workflow._apply_force_skip(
            plan, expanded_ids, note=note, force=force, emit=False
        )
        if scan_bypass is not None:
            _record_forced_scan_gate_override(
                plan, scan_bypass, note=note, append=resolve_workflow.append_log_entry
            )
        step_messages = finalize_workflow_resolution(plan, expanded_ids, note)
        synthetic_state = copy.deepcopy(state)
        reconciled = _reconcile_plan_in_memory(
            args, plan, synthetic_state, expanded_ids
        )
        synthetic_plan = copy.deepcopy(plan) if reconciled else None

        def _after_commit() -> None:
            if force_skip_warned:
                print(
                    colorize(
                        "  WARNING: Skipping triage requirement — this is logged.",
                        "yellow",
                    )
                )
            for message in step_messages:
                print(colorize(message, "green"))
            for synthetic_id in expanded_ids:
                print(colorize(f"  Resolved: {synthetic_id}", "green"))
            if reconciled and synthetic_plan is not None:
                try:
                    maybe_append_execution_drain(
                        synthetic_state,
                        synthetic_plan,
                        trigger_action="workflow_resolve",
                        issue_ids=expanded_ids,
                        phase_before=phase_before,
                        source_command="plan resolve",
                    )
                    maybe_append_entered_planning(
                        synthetic_state,
                        synthetic_plan,
                        source_command="plan resolve",
                        trigger_action="workflow_resolve",
                        issue_ids=expanded_ids,
                        phase_before=phase_before,
                    )
                except Exception:
                    logging.getLogger(__name__).warning(
                        "Failed to append progression event after workflow resolve",
                        exc_info=True,
                    )

        return _after_commit

    return _before_real


__all__ = ["make_workflow_before_real", "preflight_workflow_resolution"]
