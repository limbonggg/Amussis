"""Shared triage-start gate used by stage commands."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from amussis.base.output.terminal import colorize
from amussis.engine.plan_state import PlanModel
from amussis.state_io import StateModel

from ..lifecycle import TriageLifecycleDeps, TriageStartOutcome
from ..services import TriageServices
from ..validation.refusals import captured_stdout, refuse_blocked


def start_triage_if_needed(
    plan: PlanModel,
    state: StateModel | None,
    *,
    resolved_services: TriageServices,
    ensure_triage_started_fn: Callable[..., TriageStartOutcome],
    has_triage_in_queue_fn: Callable[[PlanModel], bool],
    inject_triage_stages_fn: Callable[[PlanModel], Any],
    attestation: str | None,
) -> None:
    """Auto-start planning mode when triage is not already in the queue."""
    if has_triage_in_queue_fn(plan):
        return
    start_outcome, blocked_reason = captured_stdout(
        ensure_triage_started_fn,
        plan,
        services=resolved_services,
        state=state,
        attestation=attestation,
        deps=TriageLifecycleDeps(
            has_triage_in_queue=has_triage_in_queue_fn,
            inject_triage_stages=inject_triage_stages_fn,
        ),
    )
    if start_outcome.status == "blocked":
        raise refuse_blocked(blocked_reason or "Triage cannot start yet.")
    if start_outcome.status == "started":
        print(colorize("  Planning mode auto-started (7 stages queued).", "cyan"))
