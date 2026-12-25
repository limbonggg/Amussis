"""Tests for triage dependency chain validation in cmd_plan_resolve."""

from __future__ import annotations

import argparse

import pytest

import amussis.app.commands.plan.override.resolve_cmd as override_mod
import amussis.app.commands.plan.override.resolve_workflow as override_workflow_mod
from amussis.engine.plan_ops import blocked_triage_stages as _blocked_triage_stages
from amussis.base.exception_sets import CommandError
from amussis.engine._plan.schema import empty_plan
from amussis.engine._plan.schema.constants import TRIAGE_STAGE_IDS


def _plan_with_triage_stages(*confirmed_stages: str) -> dict:
    """Build a plan with all triage stages in queue, some confirmed."""
    plan = empty_plan()
    plan["queue_order"] = list(TRIAGE_STAGE_IDS)
    meta = plan.setdefault("epic_triage_meta", {})
    stages = meta.setdefault("triage_stages", {})
    for name in confirmed_stages:
        stages[name] = {
            "stage": name,
            "report": f"Report for {name}",
            "timestamp": "2025-06-01T00:00:00Z",
            "confirmed_at": "2025-06-01T00:01:00Z",
        }
    return plan


def _args(**overrides) -> argparse.Namespace:
    defaults = {
        "patterns": [],
        "attest": None,
        "note": None,
        "confirm": False,
        "force_resolve": False,
        "state": None,
        "lang": None,
        "path": None,
        "exclude": None,
    }
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


class TestBlockedTriageStages:
    def test_nothing_confirmed_blocks_all_except_strategize(self):
        plan = _plan_with_triage_stages()
        blocked = _blocked_triage_stages(plan)
        assert "triage::strategize" not in blocked
        assert blocked["triage::observe"] == ["triage::strategize"]
        assert blocked["triage::reflect"] == ["triage::observe"]
        assert blocked["triage::organize"] == ["triage::reflect"]
        assert blocked["triage::enrich"] == ["triage::organize"]
        assert blocked["triage::sense-check"] == ["triage::enrich"]
        assert blocked["triage::commit"] == ["triage::sense-check"]

    def test_observe_confirmed_unblocks_reflect(self):
        plan = _plan_with_triage_stages("observe")
        blocked = _blocked_triage_stages(plan)
        assert "triage::observe" not in blocked
        assert "triage::reflect" not in blocked
        assert blocked["triage::organize"] == ["triage::reflect"]

    def test_all_confirmed_returns_empty(self):
        plan = _plan_with_triage_stages(
            "observe",
            "reflect",
            "organize",
            "enrich",
            "sense-check",
            "commit",
        )
        assert _blocked_triage_stages(plan) == {}

    def test_no_triage_in_queue_returns_empty(self):
        plan = empty_plan()
        plan["queue_order"] = ["some::issue"]
        assert _blocked_triage_stages(plan) == {}

    def test_missing_queue_id_for_unconfirmed_stage_still_blocks_later_stage(self):
        plan = empty_plan()
        plan["queue_order"] = ["triage::enrich", "triage::sense-check", "triage::commit"]
        plan["epic_triage_meta"] = {
            "triage_stages": {"organize": {"report": "cluster plan"}},
        }
        blocked = _blocked_triage_stages(plan)
        assert blocked["triage::enrich"] == ["triage::organize"]


def test_plan_resolve_rejects_blocked_triage_stage(monkeypatch, capsys):
    """cmd_plan_resolve refuses to resolve triage::reflect when observe is incomplete."""
    plan = _plan_with_triage_stages()

    monkeypatch.setattr(override_workflow_mod, "load_plan", lambda *a, **kw: plan)

    saved_plans = []
    monkeypatch.setattr(override_workflow_mod, "save_plan", lambda p, *a, **kw: saved_plans.append(p))

    args = _args(patterns=["triage::reflect"])
    with pytest.raises(CommandError) as excinfo:
        override_mod.cmd_plan_resolve(args)
    assert excinfo.value.exit_code == 3

    out = capsys.readouterr().out
    assert "Cannot resolve" in out
    assert "observe" in out
    assert len(saved_plans) == 0


def test_plan_resolve_allows_unblocked_triage_stage(monkeypatch, capsys):
    """cmd_plan_resolve resolves triage::reflect when observe is already confirmed."""
    plan = _plan_with_triage_stages("observe")

    monkeypatch.setattr(override_workflow_mod, "load_plan", lambda *a, **kw: plan)
    monkeypatch.setattr(override_workflow_mod, "queue_boundary_ready", lambda *_a, **_k: False)

    saved_plans = []
    monkeypatch.setattr(override_workflow_mod, "save_plan", lambda p, *a, **kw: saved_plans.append(p))

    args = _args(patterns=["triage::reflect"])
    override_mod.cmd_plan_resolve(args)

    out = capsys.readouterr().out
    assert "Resolved" in out
    assert len(saved_plans) == 1


def test_plan_resolve_force_resolve_overrides_block(monkeypatch, capsys):
    """--force-resolve allows resolving a blocked triage stage."""
    plan = _plan_with_triage_stages()

    monkeypatch.setattr(override_workflow_mod, "load_plan", lambda *a, **kw: plan)
    monkeypatch.setattr(override_workflow_mod, "queue_boundary_ready", lambda *_a, **_k: False)

    saved_plans = []
    monkeypatch.setattr(override_workflow_mod, "save_plan", lambda p, *a, **kw: saved_plans.append(p))

    args = _args(
        patterns=["triage::reflect"],
        force_resolve=True,
        note="Reviewed the blocked dependency and forcing the stage.",
    )
    override_mod.cmd_plan_resolve(args)

    out = capsys.readouterr().out
    assert "Resolved" in out
    assert len(saved_plans) == 1


def test_plan_resolve_observe_requires_strategize(monkeypatch, capsys):
    """triage::observe is blocked until strategize is complete."""
    plan = _plan_with_triage_stages()

    monkeypatch.setattr(override_workflow_mod, "load_plan", lambda *a, **kw: plan)
    monkeypatch.setattr(override_workflow_mod, "queue_boundary_ready", lambda *_a, **_k: False)

    saved_plans = []
    monkeypatch.setattr(override_workflow_mod, "save_plan", lambda p, *a, **kw: saved_plans.append(p))

    args = _args(patterns=["triage::observe"])
    with pytest.raises(CommandError) as excinfo:
        override_mod.cmd_plan_resolve(args)
    assert excinfo.value.exit_code == 3

    out = capsys.readouterr().out
    assert "Cannot resolve" in out
    assert "strategize" in out
    assert len(saved_plans) == 0
