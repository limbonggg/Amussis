"""Shared state/plan fixtures for triage-guardrail tests."""

from __future__ import annotations

from amussis.engine._plan.schema import empty_plan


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
    plan = empty_plan()
    plan["plan_start_scores"] = {"strict": 72.0}
    plan["epic_triage_meta"] = {"triaged_ids": ["review::old"]}
    return plan


def pending_triage_state() -> dict:
    return {
        "issues": {
            "obj::1": {
                "id": "obj::1",
                "status": "open",
                "detector": "complexity",
                "summary": "Objective work still open",
            },
            "review::old": {
                "id": "review::old",
                "status": "open",
                "detector": "review",
                "summary": "Previously triaged review issue",
                "detail": {"dimension": "naming"},
            },
            "review::new": {
                "id": "review::new",
                "status": "open",
                "detector": "review",
                "summary": "New review issue",
                "detail": {"dimension": "naming"},
            },
        }
    }


__all__ = [
    "first_cycle_plan",
    "first_cycle_state",
    "pending_triage_plan",
    "pending_triage_state",
]
