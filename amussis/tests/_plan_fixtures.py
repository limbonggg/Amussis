"""Shared plan and state fixtures for plan-operation tests."""

from __future__ import annotations

from amussis.engine._plan.schema import empty_plan
from amussis.engine.contracts.issues import ensure_work_item_semantics


def _plan_with_queue(*ids: str) -> dict:
    plan = empty_plan()
    plan["queue_order"] = list(ids)
    return plan


def _state_with_issues(*ids: str, status: str = "open") -> dict:
    issues = {}
    for fid in ids:
        parts = fid.split("::")
        detector = parts[0] if len(parts) > 1 else "test"
        issue = {
            "id": fid,
            "status": status,
            "detector": detector,
            "file": "test.py",
            "tier": 1,
            "confidence": "high",
            "summary": f"Issue {fid}",
        }
        ensure_work_item_semantics(issue)
        issues[fid] = issue
    return {
        "work_items": issues,
        "issues": issues,
        "scan_count": 5,
        "last_scan": "2026-01-01T00:00:00+00:00",
    }
