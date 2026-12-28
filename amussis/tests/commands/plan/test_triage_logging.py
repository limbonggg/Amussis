"""Tests for triage stage logging (execution_log entries)."""

from __future__ import annotations

import amussis.app.commands.plan.triage.cmd as triage_mod
from amussis.engine.plan_ops import append_log_entry
from amussis.tests.commands.plan._triage_test_helpers import (
    TWO_ISSUE_VERDICT_REPORT,
    add_fix_names_cluster,
    fake_args as _fake_args,
    patch_triage,
    recorded_plan_with_stages as _plan_with_stages,
    state_with_review_issues as _state_with_review_issues,
)


def _patch_triage(monkeypatch, plan, state, save_plan_fn=None):
    """Apply standard triage monkeypatches with real execution-log appends."""
    patch_triage(
        monkeypatch,
        plan,
        state,
        save_plan_fn,
        append_log_entry=append_log_entry,
    )


def _log_actions(plan: dict) -> list[str]:
    """Extract action names from execution log."""
    return [e.get("action", "") for e in plan.get("execution_log", [])]


class TestObserveLogging:
    def test_observe_stage_logs_entry(self, monkeypatch, capsys):
        plan = _plan_with_stages("strategize", confirmed=True)
        state = _state_with_review_issues("r1", "r2")

        _patch_triage(monkeypatch, plan, state)

        args = _fake_args(stage="observe", report=TWO_ISSUE_VERDICT_REPORT)
        triage_mod.cmd_plan_triage(args)
        assert "triage_observe" in _log_actions(plan)


class TestConfirmObserveLogging:
    def test_confirm_observe_logs_entry(self, monkeypatch, capsys):
        plan = _plan_with_stages("observe")
        state = _state_with_review_issues("r1", "r2")

        _patch_triage(monkeypatch, plan, state)

        attestation = "I have thoroughly reviewed all 2 issues across abstraction_fitness dimension and identified root causes in modules"
        args = _fake_args(confirm="observe", attestation=attestation)
        triage_mod.cmd_plan_triage(args)
        assert "triage_confirm_observe" in _log_actions(plan)


class TestReflectLogging:
    def test_reflect_stage_logs_entry(self, monkeypatch, capsys):
        plan = _plan_with_stages("observe", confirmed=True)
        state = _state_with_review_issues("r1", "r2")

        _patch_triage(monkeypatch, plan, state)

        report = "A sufficiently long report about strategy and comparing issues r1 r2 against completed work and more text"
        args = _fake_args(stage="reflect", report=report)
        triage_mod.cmd_plan_triage(args)
        assert "triage_reflect" in _log_actions(plan)


class TestCompleteLogging:
    def test_complete_logs_entry(self, monkeypatch, capsys):
        plan = _plan_with_stages(
            "observe",
            "reflect",
            "organize",
            "enrich",
            "sense-check",
            confirmed=True,
        )
        add_fix_names_cluster(plan)
        state = _state_with_review_issues("r1")

        _patch_triage(monkeypatch, plan, state)

        strategy = "A detailed strategy describing execution order, priorities, verification approach, " * 3
        args = _fake_args(complete=True, strategy=strategy)
        triage_mod.cmd_plan_triage(args)
        assert "triage_complete" in _log_actions(plan)
