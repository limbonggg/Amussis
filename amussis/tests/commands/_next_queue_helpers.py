"""Shared issue/queue builders for the next and plan-queue command tests."""

from __future__ import annotations

import argparse

import amussis.app.commands.next.queue_flow as queue_flow_mod
from amussis.base.config import ConfigView
from amussis.engine._plan.schema import empty_plan


def make_issue(
    issue_id: str,
    *,
    file: str | None = None,
    detector: str = "smells",
    status: str = "open",
) -> dict:
    if file is None:
        parts = issue_id.split("::")
        file = parts[1] if len(parts) >= 2 else f"{parts[0]}.py"
        if not file.startswith("src/"):
            file = f"src/{file}"
    return {
        "id": issue_id,
        "detector": detector,
        "file": file,
        "summary": issue_id,
        "status": status,
        "detail": {},
    }


def make_args(**overrides) -> argparse.Namespace:
    base = {
        "count": 10,
        "scope": None,
        "status": "open",
        "group": "item",
        "explain": False,
        "cluster": None,
        "include_skipped": False,
        "output": None,
        "format": "terminal",
    }
    base.update(overrides)
    return argparse.Namespace(**base)


def make_state(*issues: dict) -> dict:
    return {
        "issues": {issue["id"]: issue for issue in issues},
        "work_items": {issue["id"]: issue for issue in issues},
        "dimension_scores": {},
        "scan_path": ".",
        "potentials": {},
        "scan_count": 5,
        "last_scan": "2026-01-01T00:00:00Z",
    }


def make_plan(*issues: dict, clusters: dict | None = None) -> dict:
    plan = empty_plan()
    plan["queue_order"] = [issue["id"] for issue in issues]
    plan["plan_start_scores"] = {"strict": 75.0}
    plan["refresh_state"]["postflight_scan_completed_at_scan_count"] = 5
    if clusters is not None:
        plan["clusters"] = clusters
    return plan


def run_queue(plan: dict, state: dict, **overrides) -> list[dict]:
    written: list[dict] = []
    queue_flow_mod.build_and_render_execution_queue(
        make_args(**overrides),
        state,
        ConfigView.from_mapping({}),
        deps=queue_flow_mod.QueueRenderDeps(
            load_plan_fn=lambda: plan,
            write_query_fn=lambda payload: written.append(payload),
        ),
    )
    return written
