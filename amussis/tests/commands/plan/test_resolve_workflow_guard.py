"""The run-scan refusal follows ``postflight_scan_pending``, not stale rows."""

from __future__ import annotations

import argparse

import pytest

import amussis.app.commands.plan.override.resolve_workflow as resolve_workflow_mod
from amussis.app.commands.plan.override.resolve_workflow_guard import (
    refuse_active_run_scan,
)
from amussis.base.exception_sets import PlanGateBlockedError
from amussis.engine.plan_state import WORKFLOW_RUN_SCAN_ID
from amussis.tests.commands.plan._plan_workflow_helpers import (
    patch_workflow_pending_refusal,
    run_resolved_workflow_case,
)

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

    patch_workflow_pending_refusal(monkeypatch, plan, calls)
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
    outcome, calls = run_resolved_workflow_case(
        monkeypatch, plan, issue_id=_RUN_SCAN, capsys=capsys
    )
    assert outcome.status == "handled"
    assert ("purge", [_RUN_SCAN]) in calls
