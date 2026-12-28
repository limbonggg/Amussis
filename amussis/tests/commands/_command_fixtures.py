"""Shared fixtures for command-level tests."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from amussis.engine._plan.schema import empty_plan


def queue_command_args(**overrides: Any) -> SimpleNamespace:
    """Build the argparse-like namespace shared by queue command tests."""
    base = {
        "count": 1,
        "scope": None,
        "status": "open",
        "group": "item",
        "format": "terminal",
        "explain": False,
        "output": None,
        "lang": None,
        "path": ".",
        "state": None,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def call_print_score_section(flow_mod: Any) -> Any:
    """Call ``print_score_section`` with the default status test conversation."""
    return flow_mod.print_score_section(
        state={},
        scores=SimpleNamespace(
            overall=90.0, objective=95.0, strict=85.0, verified=84.0
        ),
        plan={},
        target_strict_score=95.0,
        ctx=SimpleNamespace(),
    )


def triage_pending_plan() -> dict:
    """Plan with pending epic triage behind an objective work item."""
    plan = empty_plan()
    plan["plan_start_scores"] = {"strict": 72.0}
    plan["epic_triage_meta"] = {"triaged_ids": ["review::old"]}
    return plan


def triage_pending_issues() -> dict:
    """Issue inventory with one objective row, one triaged and one new review."""
    return {
        "obj::1": {
            "id": "obj::1",
            "status": "open",
            "detector": "complexity",
            "summary": "Objective work still open",
            "tier": 1,
            "file": "src/a.py",
        },
        "review::old": {
            "id": "review::old",
            "status": "open",
            "detector": "review",
            "summary": "Previously triaged review issue",
            "tier": 1,
            "file": "src/b.py",
            "detail": {"dimension": "naming"},
        },
        "review::new": {
            "id": "review::new",
            "status": "open",
            "detector": "review",
            "summary": "New review issue",
            "tier": 1,
            "file": "src/c.py",
            "detail": {"dimension": "naming"},
        },
    }
