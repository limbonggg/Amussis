"""Guard for resolving an active post-flight scan action."""

from __future__ import annotations

import argparse

from amussis.app.commands.helpers.state import require_issue_inventory, state_path
from amussis.engine.state_api import load_state, load_state_read_only
from amussis.base.exception_sets import PlanGateBlockedError
from amussis.engine.plan_ops import (
    expand_synthetic_patterns,
    lifecycle_scan_count,
    postflight_scan_pending,
    resolvable_synthetic_ids,
    scan_gate_status,
)
from amussis.engine.plan_state import PlanModel, WORKFLOW_RUN_SCAN_ID

from .resolve_helpers import preflight_real_patterns


def _run_scan_guard_message() -> str:
    return (
        f"Cannot resolve {WORKFLOW_RUN_SCAN_ID} — run `amussis scan` "
        "to complete the post-flight scan."
    )


def refuse_active_run_scan(plan: PlanModel, synthetic_ids: list[str]) -> None:
    """Refuse an active run-scan row instead of falsely completing its scan.

    The row is active only while ``postflight_scan_pending`` is true -- the
    same predicate ``build_run_scan_item`` serves it from. A stale completed
    row left in ``queue_order`` is ordinary bookkeeping and must resolve.
    """
    if WORKFLOW_RUN_SCAN_ID in synthetic_ids and postflight_scan_pending(plan):
        raise PlanGateBlockedError(_run_scan_guard_message())


def _scan_gate_status(
    args: argparse.Namespace, plan: PlanModel
) -> tuple[bool, int, int] | None:
    if plan.get("scan_count_at_plan_start") is None:
        return None
    state_data = load_state(state_path(args))
    return scan_gate_status(plan, lifecycle_scan_count(state_data))


def prepare_resolution_targets(
    args: argparse.Namespace,
    plan: PlanModel,
    synthetic_ids: list[str],
    real_patterns: list[str],
    *,
    state: dict | None,
) -> list[str]:
    """Validate and expand synthetic targets before finalizing either half.

    Synthetic-only batches refuse an active run-scan row before expansion.
    Mixed batches validate synthetic patterns first, then preflight the real
    half before refusing an active run-scan row, so a real-half refusal always
    wins without hiding an unknown synthetic id.
    """
    resolvable = set(resolvable_synthetic_ids(plan))
    if not real_patterns:
        refuse_active_run_scan(plan, synthetic_ids)
    if postflight_scan_pending(plan):
        resolvable.add(WORKFLOW_RUN_SCAN_ID)
    expanded = expand_synthetic_patterns(synthetic_ids, resolvable)
    if real_patterns:
        if not isinstance(state, dict):
            state = load_state_read_only(state_path(args))
        require_issue_inventory(state)
        preflight_real_patterns(plan, real_patterns, state=state)
    refuse_active_run_scan(plan, expanded)
    return expanded


__all__ = ["prepare_resolution_targets", "refuse_active_run_scan"]
