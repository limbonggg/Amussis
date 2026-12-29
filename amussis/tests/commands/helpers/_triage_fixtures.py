"""Shared state/plan fixtures for triage-guardrail tests."""

from __future__ import annotations

from amussis.engine._plan.schema import empty_plan
from amussis.tests.commands._command_fixtures import (
    triage_pending_issues,
    triage_pending_plan,
)


def first_cycle_plan() -> dict:
    plan = empty_plan()
    plan["epic_triage_meta"] = {}
    return plan


def first_cycle_state() -> dict:
    return {
        "last_scan": "2026-03-12T10:00:00Z",
        "issues": {
            "review::new": {
                "id": "review::new",
                "status": "open",
                "detector": "review",
                "summary": "Imported review issue",
                "detail": {"dimension": "naming"},
            },
        },
    }


def pending_triage_plan() -> dict:
    return triage_pending_plan()


def pending_triage_state() -> dict:
    return {"issues": triage_pending_issues()}


__all__ = [
    "first_cycle_plan",
    "first_cycle_state",
    "pending_triage_plan",
    "pending_triage_state",
]
