"""The run-scan refusal follows ``postflight_scan_pending``, not stale rows."""

from __future__ import annotations

import argparse

import pytest

import amussis.app.commands.plan.override.resolve_workflow as resolve_workflow_mod
import amussis.engine._plan.operations.workflow_resolution as workflow_resolution_mod
from amussis.app.commands.plan.override.resolve_workflow_guard import (
    refuse_active_run_scan,
)
from amussis.base.exception_sets import PlanGateBlockedError
from amussis.engine.plan_state import WORKFLOW_RUN_SCAN_ID

_RUN_SCAN = WORKFLOW_RUN_SCAN_ID


def test_active_run_scan_refuses_even_when_not_in_queue_order() -> None:
    plan = {"queue_order": [], "refresh_state": {}}

    with pytest.raises(PlanGateBlockedError) as excinfo:
        refuse_active_run_scan(plan, [_RUN_SCAN])

    assert "amussis scan" in excinfo.value.message


def test_completed_run_scan_row_left_in_queue_order_is_not_active() -> None:
    plan = {
        "queue_order": [_RUN_SCAN],
        "refresh_state": {"postflight_scan_completed_at_scan_count": 2},
    }

    assert refuse_active_run_scan(plan, [_RUN_SCAN]) is None


@pytest.mark.parametrize("synthetic_ids", [[_RUN_SCAN], ["workflow::*"]])
def test_pending_run_scan_not_in_queue_refuses_before_pattern_expansion(
    monkeypatch,
    synthetic_ids,
) -> None:
    plan = {"queue_order": [], "clusters": {}, "refresh_state": {}}
    calls: list[str] = []

    monkeypatch.setattr(resolve_workflow_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(
        resolve_workflow_mod, "blocked_triage_stages", lambda _plan: {}
    )
    monkeypatch.setattr(
        workflow_resolution_mod,
        "purge_ids",
        lambda *_a, **_k: calls.append("purge"),
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "save_plan",
        lambda *_a, **_k: calls.append("save"),
    )
    args = argparse.Namespace(
        force_resolve=False, state=None, lang=None, path=".", exclude=None
    )

    with pytest.raises(PlanGateBlockedError) as excinfo:
        resolve_workflow_mod.resolve_workflow_patterns(
            args,
            synthetic_ids=synthetic_ids,
            real_patterns=[],
            note=None,
        )

    assert "amussis scan" in excinfo.value.message
    assert calls == []


def test_stale_completed_run_scan_resolves_instead_of_refusing(
    monkeypatch, capsys
) -> None:
    plan = {
        "queue_order": [_RUN_SCAN],
        "clusters": {},
        "refresh_state": {"postflight_scan_completed_at_scan_count": 2},
    }
    calls: list[tuple[str, list[str]]] = []

    monkeypatch.setattr(resolve_workflow_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(
        resolve_workflow_mod, "blocked_triage_stages", lambda _plan: {}
    )
    monkeypatch.setattr(
        workflow_resolution_mod,
        "purge_ids",
        lambda _plan, ids: calls.append(("purge", list(ids))),
    )
    monkeypatch.setattr(
        workflow_resolution_mod,
        "auto_complete_steps",
        lambda _plan: [],
    )
    monkeypatch.setattr(
        workflow_resolution_mod,
        "append_log_entry",
        lambda *_a, **_k: calls.append(("log", [])),
    )
    monkeypatch.setattr(resolve_workflow_mod, "save_plan", lambda *_a, **_k: None)
    monkeypatch.setattr(
        resolve_workflow_mod, "queue_boundary_ready", lambda *_a, **_k: False
    )

    args = argparse.Namespace(
        force_resolve=False, state=None, lang=None, path=".", exclude=None
    )
    outcome = resolve_workflow_mod.resolve_workflow_patterns(
        args,
        synthetic_ids=[_RUN_SCAN],
        real_patterns=[],
        note=None,
    )

    assert outcome.status == "handled"
    assert ("purge", [_RUN_SCAN]) in calls
    assert "Resolved: workflow::run-scan" in capsys.readouterr().out
