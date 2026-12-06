"""Scan must describe the work `amussis next` actually serves first.

On a fresh boundary the execution queue serves the initial subjective review
before any objective item.  The scan's ``Top action`` line and the frozen-score
nudge used to describe the impact-ranked narrative action / the objective
backlog instead, telling an agent to start work that ``next`` would not show.
The oracle here is the head of the real ``next`` payload built by the same
queue path the CLI uses.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import amussis.app.commands.scan.plan_nudge as plan_nudge_mod
import amussis.app.commands.scan.reporting.agent_context as agent_context_mod
from amussis.app.commands.next.queue_flow import (
    QueueRenderDeps,
    build_and_render_execution_queue,
)
from amussis.base.config import ConfigView
from amussis.engine.contracts.review_dimensions.metadata import DISPLAY_NAMES
from amussis.intelligence.narrative.served_queue import served_queue_head

_DIM_KEYS = ("naming_quality", "logic_clarity", "type_safety")
_EXPECTED_HEAD = "Initial review of 3 unscored subjective dimensions"

_OBJECTIVE_ISSUES = [
    {
        "id": "obj-1",
        "detector": "complexity",
        "file": "src/app.py",
        "status": "open",
        "tier": 2,
        "confidence": "high",
    },
    {
        "id": "obj-2",
        "detector": "naming",
        "file": "src/util.py",
        "status": "open",
        "tier": 3,
        "confidence": "medium",
    },
]


def _fresh_boundary_state_and_plan() -> tuple[dict, dict]:
    """A scan-boundary state whose queue head is the initial subjective review."""
    work_items = {issue["id"]: dict(issue) for issue in _OBJECTIVE_ISSUES}
    state: dict = {
        "work_items": work_items,
        "issues": work_items,
        "scan_count": 1,
        "last_scan": "2026-03-08T00:00:00Z",
        "dimension_scores": {},
        "subjective_assessments": {},
        "scan_path": None,
    }
    subjective_ids: list[str] = []
    for key in _DIM_KEYS:
        display = DISPLAY_NAMES[key]
        state["dimension_scores"][display] = {
            "score": 0,
            "strict": 0,
            "failing": 0,
            "checks": 0,
            "detectors": {
                "subjective_assessment": {
                    "placeholder": True,
                    "dimension_key": key,
                }
            },
        }
        state["subjective_assessments"][key] = {"score": 0, "placeholder": True}
        subjective_ids.append(f"subjective::{key}")

    plan: dict = {
        "queue_order": [*subjective_ids, "obj-1", "obj-2"],
        "clusters": {
            "auto/initial-review": {
                "name": "auto/initial-review",
                "description": _EXPECTED_HEAD,
                "issue_ids": subjective_ids,
                "auto": True,
                "cluster_key": "subjective::unscored",
            },
        },
        "skipped": {},
        "active_cluster": None,
        "plan_start_scores": {"strict": 50.0},
        "refresh_state": {"lifecycle_phase": "plan"},
    }
    return state, plan


def _next_head_summary(state: dict, plan: dict, capsys) -> str:
    """Run the real `next --format json` path and return its first item summary."""
    args = SimpleNamespace(
        count=1,
        format="json",
        status="open",
        scope=None,
        group="item",
        explain=False,
        cluster=None,
        include_skipped=False,
        output=None,
    )
    deps = QueueRenderDeps(
        load_plan_fn=lambda: plan,
        write_query_fn=lambda _payload: None,
        resolve_lang_fn=lambda _args: None,
    )
    build_and_render_execution_queue(
        args, state, ConfigView.from_mapping({}), deps=deps
    )
    payload = json.loads(capsys.readouterr().out)
    return payload["items"][0]["summary"]


def _scan_summary(state: dict, plan: dict, monkeypatch, capsys) -> str:
    monkeypatch.setenv("AMUSSIS_AGENT", "1")
    monkeypatch.setattr(agent_context_mod, "load_plan", lambda: plan)
    agent_context_mod.print_llm_summary(
        state,
        badge_path=None,
        narrative={
            "headline": "First scan complete",
            "strategy": {"hint": "Parallelize"},
            "actions": [
                {
                    "command": "amussis show orphaned --status open",
                    "description": "1 orphaned issues",
                }
            ],
        },
        diff=None,
    )
    return capsys.readouterr().out


def test_next_serves_the_initial_subjective_review(capsys):
    """Pin the serving order both scan surfaces are required to describe."""
    state, plan = _fresh_boundary_state_and_plan()

    assert _next_head_summary(state, plan, capsys) == _EXPECTED_HEAD


def test_stale_active_cluster_head_matches_next(capsys):
    """A persisted focus the plan dropped must not empty the described head."""
    state, plan = _fresh_boundary_state_and_plan()
    plan["active_cluster"] = "auto/gone"

    expected = _next_head_summary(state, plan, capsys)

    head = served_queue_head(state, plan)
    assert head is not None
    assert head["summary"] == expected


def test_scan_top_action_names_the_served_review_not_the_narrative_action(
    monkeypatch, capsys
):
    """The narrative's top action is impact-ranked, not queue-ordered."""
    state, plan = _fresh_boundary_state_and_plan()

    out = _scan_summary(state, plan, monkeypatch, capsys)

    assert f"Top action: `amussis next` — {_EXPECTED_HEAD}" in out
    assert "Top action: `amussis show orphaned" not in out


def test_plan_nudge_says_next_starts_with_the_served_review(
    monkeypatch, capsys
):
    """The frozen-score reminder must not promise objective work first."""
    state, plan = _fresh_boundary_state_and_plan()
    monkeypatch.setattr(plan_nudge_mod, "load_plan", lambda: plan)

    plan_nudge_mod.print_plan_workflow_nudge(state)
    out = capsys.readouterr().out

    assert "Workflow: 2 objective items remaining." in out
    assert f"`amussis next` starts with: {_EXPECTED_HEAD}" in out
    assert "use `amussis next` to begin" not in out


def _objective_head_state_and_plan() -> tuple[dict, dict]:
    """The same fixture after the review: the queue head is objective work."""
    state, plan = _fresh_boundary_state_and_plan()
    for key in _DIM_KEYS:
        state["dimension_scores"][DISPLAY_NAMES[key]]["score"] = 100
        state["dimension_scores"][DISPLAY_NAMES[key]]["strict"] = 100
        state["dimension_scores"][DISPLAY_NAMES[key]]["detectors"][
            "subjective_assessment"
        ]["placeholder"] = False
        state["subjective_assessments"][key] = {"score": 100, "placeholder": False}
    plan = {
        **plan,
        "queue_order": ["obj-1", "obj-2"],
        "clusters": {},
    }
    return state, plan


def test_surfaces_keep_the_narrative_and_begin_wording_when_head_is_objective(
    monkeypatch, capsys
):
    """Only a subjective-review head is re-described; objective phases keep
    the impact-ranked action and the original ``to begin`` sentence."""
    state, plan = _objective_head_state_and_plan()
    monkeypatch.setenv("AMUSSIS_AGENT", "1")
    monkeypatch.setattr(agent_context_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(plan_nudge_mod, "load_plan", lambda: plan)

    plan_nudge_mod.print_plan_workflow_nudge(state)
    nudge_out = capsys.readouterr().out
    agent_context_mod.print_llm_summary(
        state,
        badge_path=None,
        narrative={
            "headline": "Execution",
            "strategy": {"hint": "Follow the plan"},
            "actions": [
                {
                    "command": "amussis show orphaned --status open",
                    "description": "1 orphaned issues",
                }
            ],
        },
        diff=None,
    )
    summary_out = capsys.readouterr().out

    assert "use `amussis next` to begin" in nudge_out
    assert "Top action: `amussis show orphaned --status open`" in summary_out
