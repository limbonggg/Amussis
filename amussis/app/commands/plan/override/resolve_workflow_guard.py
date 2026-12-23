"""Guard for resolving an active post-flight scan action."""

from __future__ import annotations

from amussis.base.exception_sets import PlanGateBlockedError
from amussis.engine.plan_ops import postflight_scan_pending
from amussis.engine.plan_state import PlanModel, WORKFLOW_RUN_SCAN_ID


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


__all__ = ["refuse_active_run_scan"]
