"""Guard for resolving an active post-flight scan action."""

from __future__ import annotations

import argparse

from amussis import state as state_mod
from amussis.app.commands.helpers.state import state_path
from amussis.base.exception_sets import PlanGateBlockedError
from amussis.engine.plan_ops import (
    expand_synthetic_patterns,
    postflight_scan_pending,
    resolvable_synthetic_ids,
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
    elif postflight_scan_pending(plan):
        resolvable.add(WORKFLOW_RUN_SCAN_ID)
    expanded = expand_synthetic_patterns(synthetic_ids, resolvable)
    if real_patterns:
        if not isinstance(state, dict):
            state = state_mod.load_state(state_path(args))
        preflight_real_patterns(plan, real_patterns, state=state)
    refuse_active_run_scan(plan, expanded)
    return expanded


__all__ = ["prepare_resolution_targets", "refuse_active_run_scan"]
