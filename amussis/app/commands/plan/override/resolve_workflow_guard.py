"""Guard for resolving an active post-flight scan action."""

from __future__ import annotations

from amussis.base.exception_sets import PlanGateBlockedError
from amussis.engine.plan_state import PlanModel, WORKFLOW_RUN_SCAN_ID


def _run_scan_guard_message() -> str:
    return (
        f"Cannot resolve {WORKFLOW_RUN_SCAN_ID} — run `amussis scan` "
        "to complete the post-flight scan."
    )


def refuse_active_run_scan(plan: PlanModel, synthetic_ids: list[str]) -> None:
    """Refuse an active run-scan row instead of falsely completing its scan."""
    if (
        WORKFLOW_RUN_SCAN_ID in synthetic_ids
        and WORKFLOW_RUN_SCAN_ID in plan.get("queue_order", [])
    ):
        raise PlanGateBlockedError(_run_scan_guard_message())


__all__ = ["refuse_active_run_scan"]
