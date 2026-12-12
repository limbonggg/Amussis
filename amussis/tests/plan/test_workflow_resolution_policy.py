"""Workflow-resolution plan policy owned by ``engine._plan``."""

from __future__ import annotations

import pytest

from amussis.base.exception_sets import UsageError
from amussis.engine._plan.operations import workflow_resolution
from amussis.engine._plan.schema import empty_plan


def test_resolvable_membership_covers_every_purge_surface() -> None:
    plan = empty_plan()
    plan["queue_order"] = ["triage::observe", "unused::src/a.py::X"]
    plan["skipped"] = {"workflow::run-scan": {"kind": "temporary"}}
    plan["promoted_ids"] = ["workflow::score-checkpoint"]
    plan["clusters"] = {"cluster-a": {"issue_ids": ["strategy::owner-boundary"]}}
    plan["epic_triage_meta"] = {"triage_stages": {"reflect": {"recorded_at": "2026-01-01T00:00:00Z"}}}

    resolvable = workflow_resolution.resolvable_synthetic_ids(plan)

    assert {
        "triage::observe",
        "workflow::run-scan",
        "workflow::score-checkpoint",
        "strategy::owner-boundary",
        "triage::reflect",
    } <= resolvable
    assert "unused::src/a.py::X" in resolvable


def test_expand_glob_patterns_and_refuse_unmatched() -> None:
    resolvable = {"workflow::run-scan", "triage::observe"}

    assert workflow_resolution.expand_synthetic_patterns(
        ["workflow::*", "workflow::run-scan", "triage::observe"], resolvable
    ) == ["workflow::run-scan", "triage::observe"]

    with pytest.raises(UsageError, match="workflow::missing"):
        workflow_resolution.expand_synthetic_patterns(
            ["workflow::missing"], resolvable
        )


def test_expand_refuses_retired_subjective_patterns_with_rereview_door() -> None:
    resolvable = {"workflow::run-scan"}

    with pytest.raises(UsageError, match="review --prepare"):
        workflow_resolution.expand_synthetic_patterns(
            ["subjective::*"], resolvable
        )

    with pytest.raises(UsageError, match="subjective::naming_quality"):
        workflow_resolution.expand_synthetic_patterns(
            ["subjective::naming_quality"], resolvable
        )


def test_finalize_purges_autocompletes_and_logs(monkeypatch) -> None:
    plan = empty_plan()
    plan["queue_order"] = ["triage::observe"]
    calls: list[tuple[str, object]] = []

    monkeypatch.setattr(
        workflow_resolution,
        "purge_ids",
        lambda _plan, ids: calls.append(("purge", list(ids))),
    )
    monkeypatch.setattr(
        workflow_resolution,
        "auto_complete_steps",
        lambda _plan: ["step complete"],
    )
    monkeypatch.setattr(
        workflow_resolution,
        "append_log_entry",
        lambda _plan, action, **kwargs: calls.append(
            ("log", (action, kwargs.get("issue_ids"), kwargs.get("note")))
        ),
    )

    messages = workflow_resolution.finalize_workflow_resolution(
        plan, ["triage::observe"], "done"
    )

    assert messages == ["step complete"]
    assert calls == [
        ("purge", ["triage::observe"]),
        ("log", ("done", ["triage::observe"], "done")),
    ]


def test_triage_and_scan_gate_decisions() -> None:
    assert workflow_resolution.required_triage_stages() == {
        "strategize",
        "observe",
        "reflect",
        "organize",
        "enrich",
        "commit",
    }
    assert workflow_resolution.triage_gate_stage_order() == [
        "observe",
        "reflect",
        "organize",
        "enrich",
        "commit",
    ]

    plan = empty_plan()
    plan["queue_order"] = ["triage::observe", "triage::reflect", "triage::organize"]
    plan["epic_triage_meta"] = {"triage_stages": {}}

    blocked = workflow_resolution.blocked_triage_stages(plan)
    assert blocked["triage::reflect"] == ["triage::observe"]
    assert blocked["triage::organize"] == ["triage::reflect"]

    assert workflow_resolution.missing_triage_stages(plan) == (
        workflow_resolution.required_triage_stages()
    )
    plan["epic_triage_meta"] = {"last_completed_at": "2026-01-01T00:00:00Z"}
    assert workflow_resolution.missing_triage_stages(plan) == set()

    assert workflow_resolution.scan_gate_status({"queue_order": []}, 4) is None
    plan["scan_count_at_plan_start"] = 4
    assert workflow_resolution.scan_gate_status(plan, 4) == (False, 4, 4)
    assert workflow_resolution.scan_gate_status(plan, 5) == (True, 4, 5)
