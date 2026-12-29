"""Tests for auto-start triage on --stage observe."""

from __future__ import annotations

import pytest

import amussis.app.commands.plan.triage.cmd as triage_mod
from amussis.engine._plan.triage.stage_queue import inject_triage_stages
from amussis.base.exception_sets import PlanGateBlockedError
from amussis.engine._plan.schema import empty_plan
from amussis.engine._plan.schema.constants import TRIAGE_IDS, TRIAGE_STAGE_IDS
from amussis.tests.commands.plan._triage_test_helpers import (
    FIVE_ISSUE_VERDICT_REPORT,
    patch_triage as _patch_triage,
    runner_fake_args as _fake_args,
    state_with_issues as _state_with_issues,
)


class TestAutoStartTriage:
    def test_observe_auto_starts_triage(self, monkeypatch, capsys):
        """When no triage stages in queue, --stage observe auto-starts then blocks on strategize."""
        plan = empty_plan()
        assert not any(sid in plan.get("queue_order", []) for sid in TRIAGE_IDS)

        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")
        _patch_triage(monkeypatch, plan, state)

        long_report = (
            "This is a thorough analysis of the naming and architecture issues. "
            "The main themes are inconsistent naming conventions across modules, "
            "and some architectural coupling between components."
        )
        args = _fake_args(stage="observe", report=long_report)
        with pytest.raises(PlanGateBlockedError) as excinfo:
            triage_mod.cmd_plan_triage(args)

        assert excinfo.value.exit_code == 3
        assert "Cannot observe: strategize stage not complete." in str(excinfo.value)
        assert "amussis plan triage --stage strategize" in str(excinfo.value)

        assert all(sid in plan.get("queue_order", []) for sid in TRIAGE_STAGE_IDS)
        stages = plan.get("epic_triage_meta", {}).get("triage_stages", {})
        assert "observe" not in stages
        out = capsys.readouterr().out
        assert "cannot observe" not in out.lower()
        assert "strategize stage not complete" not in out

    def test_observe_auto_start_prints_note(self, monkeypatch, capsys):
        """Auto-start prints a note about injecting triage::pending."""
        plan = empty_plan()
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")
        _patch_triage(monkeypatch, plan, state)

        long_report = (
            "This is a thorough analysis of the naming and architecture issues. "
            "The main themes are inconsistent naming conventions across modules, "
            "and some architectural coupling between components."
        )
        args = _fake_args(stage="observe", report=long_report)
        with pytest.raises(PlanGateBlockedError) as excinfo:
            triage_mod.cmd_plan_triage(args)

        assert excinfo.value.exit_code == 3
        out = capsys.readouterr().out
        assert "auto-started" in out.lower()
        assert "Planning mode auto-started (7 stages queued)." in out
        assert "Cannot observe" not in out

    def test_observe_works_normally_when_already_started(self, monkeypatch, capsys):
        """When strategize is already recorded, observe proceeds without double-injection."""
        plan = empty_plan()
        plan["queue_order"] = list(TRIAGE_STAGE_IDS)
        plan["epic_triage_meta"] = {
            "triage_stages": {
                "strategize": {
                    "stage": "strategize",
                    "report": "{}",
                    "timestamp": "2025-06-01T00:00:00Z",
                    "confirmed_at": "2025-06-01T00:00:00Z",
                    "confirmed_text": "auto-confirmed",
                }
            }
        }

        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")
        _patch_triage(monkeypatch, plan, state)

        args = _fake_args(stage="observe", report=FIVE_ISSUE_VERDICT_REPORT)
        triage_mod.cmd_plan_triage(args)

        out = capsys.readouterr().out
        assert "auto-started" not in out.lower()
        for sid in TRIAGE_STAGE_IDS:
            assert plan["queue_order"].count(sid) == 1
        stages = plan.get("epic_triage_meta", {}).get("triage_stages", {})
        assert "observe" in stages

    def test_inject_triage_stages_prepends_and_deduplicates(self):
        """Inject helper keeps one copy of each stage ID at queue front."""
        plan = {
            "queue_order": [
                "review::a.py::x1",
                TRIAGE_STAGE_IDS[2],
                "review::b.py::x2",
                TRIAGE_STAGE_IDS[0],
                TRIAGE_STAGE_IDS[4],
            ]
        }

        inject_triage_stages(plan)

        assert plan["queue_order"][: len(TRIAGE_STAGE_IDS)] == list(TRIAGE_STAGE_IDS)
        for sid in TRIAGE_STAGE_IDS:
            assert plan["queue_order"].count(sid) == 1
        assert plan["queue_order"][len(TRIAGE_STAGE_IDS) :] == [
            "review::a.py::x1",
            "review::b.py::x2",
        ]

    def test_inject_triage_stages_clears_skipped_entries(self):
        """Inject helper removes triage stage IDs from skipped."""
        plan = {
            "queue_order": ["review::a.py::x1"],
            "skipped": {
                "triage::enrich": {"kind": "temporary"},
                "triage::sense-check": {"kind": "temporary"},
                "review::z.py::x9": {"kind": "temporary"},
            },
        }

        inject_triage_stages(plan)

        assert "triage::enrich" not in plan["skipped"]
        assert "triage::sense-check" not in plan["skipped"]
        assert "review::z.py::x9" in plan["skipped"]

