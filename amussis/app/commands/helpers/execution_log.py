"""Execution-log activity counting shared across command modules."""

from __future__ import annotations

from collections import defaultdict

from amussis.engine.plan_state import PlanModel
from amussis.engine.plan_triage import ensure_execution_log


def count_log_activity_since(plan: PlanModel, since: str | None) -> dict[str, int]:
    """Count execution-log activity by action since a timestamp, or across all history."""
    counts: dict[str, int] = defaultdict(int)
    for raw_entry in ensure_execution_log(plan):
        if "timestamp" not in raw_entry or "action" not in raw_entry:
            continue
        timestamp = raw_entry["timestamp"]
        action = raw_entry["action"]
        if not isinstance(timestamp, str) or not isinstance(action, str):
            continue
        if since is not None and timestamp < since:
            continue
        counts[action] += 1
    return dict(counts)


__all__ = ["count_log_activity_since"]
