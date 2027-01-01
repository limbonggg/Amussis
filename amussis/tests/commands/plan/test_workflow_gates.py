"""Tests for triage-completion and scan-completion gates on workflow items.

workflow::score-checkpoint and workflow::create-plan require:
  1. All 4 triage stages confirmed (observe, reflect, organize, commit)
  2. A scan has run since the plan cycle started (scan_count > scan_count_at_plan_start)

Both gates can be bypassed:
  - Triage gate: --force-resolve with 50+ char note
  - Scan gate: --force-resolve, or `plan scan-gate --skip --note "..."`
"""

from __future__ import annotations

import argparse

import pytest

import amussis.app.commands.plan.override.plan_verbs as misc_mod
import amussis.app.commands.plan.override.resolve_cmd as resolve_mod
import amussis.app.commands.plan.override.resolve_workflow as resolve_workflow_mod
import amussis.app.commands.plan.override.resolve_workflow_guard as resolve_workflow_guard_mod
import amussis.app.commands.scan.plan_reconcile as reconcile_mod
from amussis import state as state_mod
from amussis.base.exception_sets import (
    CommandError,
    PlanGateBlockedError,
    UsageError,
)
from amussis.engine._plan.schema.constants import (
    WORKFLOW_CREATE_PLAN_ID,
    WORKFLOW_SCORE_CHECKPOINT_ID,
)
from amussis.engine._plan.schema import empty_plan
from amussis.engine.plan_state import load_plan, save_plan
from amussis.tests.commands.plan._plan_args import plan_args


def _resolve_expecting_refusal(args: argparse.Namespace) -> None:
    """Run resolve and assert it refused rather than exiting 0.

    Every test in this file asserts on the printed reason. The gate now raises
    instead of returning, because a refusal that exits 0 tells an agent the item
    was resolved -- so the exception is part of the contract under test, not a
    side effect to suppress.
    """
    with pytest.raises(CommandError) as excinfo:
        resolve_mod.cmd_plan_resolve(args)
    assert excinfo.value.exit_code == 3


def _plan_with_workflow_item(
    wid: str = WORKFLOW_SCORE_CHECKPOINT_ID,
    *,
    triage_complete: bool = False,
    scan_count_at_start: int | None = None,
    scan_gate_skipped: bool = False,
) -> dict:
    """Build a plan with a gated workflow item in the queue."""
    plan = empty_plan()
    plan["queue_order"] = [wid]
    if triage_complete:
        plan["epic_triage_meta"] = {
            "triage_stages": {},
            "last_completed_at": "2025-01-01T00:00:00Z",
            "last_triage": {
                "stages": {
                    stage: {"report": f"test {stage}", "timestamp": "2025-01-01T00:00:00Z"}
                    for stage in ("observe", "reflect", "organize")
                },
                "strategy": "test strategy",
            },
        }
    if scan_count_at_start is not None:
        plan["scan_count_at_plan_start"] = scan_count_at_start
    if scan_gate_skipped:
        plan["scan_gate_skipped"] = True
    return plan


def _state_with_scan_count(count: int = 5) -> dict:
    return {
        "issues": {},
        "scan_count": count,
        "last_scan": "2025-01-01T00:00:00Z",
    }


def _args(**overrides) -> argparse.Namespace:
    return plan_args(default_patterns=[WORKFLOW_SCORE_CHECKPOINT_ID], **overrides)


def _scan_gate_args(**overrides) -> argparse.Namespace:
    defaults = {
        "skip": False,
        "note": None,
        "state": None,
        "lang": None,
        "path": None,
        "exclude": None,
    }
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


def _mock_plan_io(monkeypatch, plan):
    """Patch load_plan/save_plan, return list of saved plans."""
    monkeypatch.setattr(resolve_mod, "load_plan", lambda *a, **kw: plan)
    monkeypatch.setattr(resolve_workflow_mod, "load_plan", lambda *a, **kw: plan)
    monkeypatch.setattr(misc_mod, "load_plan", lambda *a, **kw: plan)
    saved = []
    monkeypatch.setattr(resolve_workflow_mod, "save_plan", lambda p, *a, **kw: saved.append(p))
    monkeypatch.setattr(misc_mod, "save_plan", lambda p, *a, **kw: saved.append(p))
    return saved


def _mock_state(monkeypatch, state):
    """Patch state_path and load_state to return our spoofed state."""
    import amussis.state as state_mod_real
    monkeypatch.setattr(resolve_workflow_mod, "state_path", lambda args: None)
    monkeypatch.setattr(misc_mod, "state_path", lambda args: None)
    monkeypatch.setattr(state_mod_real, "load_state", lambda path=None: state)
    monkeypatch.setattr(resolve_workflow_mod.state_mod, "load_state", lambda path=None: state)
    monkeypatch.setattr(resolve_workflow_guard_mod, "load_state_preview", lambda path=None: state)
    monkeypatch.setattr(misc_mod, "load_state", lambda path=None: state)


class TestTriageGateBlocksWorkflow:
    """workflow::score-checkpoint is blocked when triage is incomplete."""

    def test_blocked_when_triage_incomplete(self, monkeypatch, capsys):
        plan = _plan_with_workflow_item(triage_complete=False)
        _mock_plan_io(monkeypatch, plan)

        _resolve_expecting_refusal(_args())

        out = capsys.readouterr().out
        assert "triage not complete" in out
        assert "observe" in out

    def test_shows_next_stage_reflect(self, monkeypatch, capsys):
        """When observe is done, should hint at reflect."""
        plan = _plan_with_workflow_item()
        plan["epic_triage_meta"] = {
            "triage_stages": {
                "observe": {"report": "done", "timestamp": "2025-01-01T00:00:00Z"},
            }
        }
        _mock_plan_io(monkeypatch, plan)

        _resolve_expecting_refusal(_args())

        out = capsys.readouterr().out
        assert "triage not complete" in out
        assert "Observe is done" in out or "reflect" in out

    def test_shows_next_stage_organize(self, monkeypatch, capsys):
        """When observe+reflect done, should hint at organize."""
        plan = _plan_with_workflow_item()
        plan["epic_triage_meta"] = {
            "triage_stages": {
                "observe": {"report": "done", "timestamp": "2025-01-01T00:00:00Z"},
                "reflect": {"report": "done", "timestamp": "2025-01-01T00:00:00Z"},
            }
        }
        _mock_plan_io(monkeypatch, plan)

        _resolve_expecting_refusal(_args())

        out = capsys.readouterr().out
        assert "triage not complete" in out
        assert "organize" in out.lower()

    def test_shows_next_stage_commit(self, monkeypatch, capsys):
        """When observe+reflect+organize done, should hint at commit."""
        plan = _plan_with_workflow_item()
        plan["epic_triage_meta"] = {
            "triage_stages": {
                "observe": {"report": "done", "timestamp": "2025-01-01T00:00:00Z"},
                "reflect": {"report": "done", "timestamp": "2025-01-01T00:00:00Z"},
                "organize": {"report": "done", "timestamp": "2025-01-01T00:00:00Z"},
            }
        }
        _mock_plan_io(monkeypatch, plan)

        _resolve_expecting_refusal(_args())

        out = capsys.readouterr().out
        assert "triage not complete" in out
        assert "commit" in out.lower()

    def test_force_resolve_requires_a_note(self, monkeypatch, capsys):
        """Force-resolve needs a non-empty --note (presence only, no length quota)."""
        plan = _plan_with_workflow_item(triage_complete=False)
        _mock_plan_io(monkeypatch, plan)

        with pytest.raises(UsageError) as excinfo:
            resolve_mod.cmd_plan_resolve(_args(
                force_resolve=True,
                note=None,
                confirm=False,
            ))

        assert excinfo.value.exit_code == 2
        assert "--note is required" in str(excinfo.value)
        assert capsys.readouterr().out == ""

    def test_force_resolve_with_long_note_passes_triage(self, monkeypatch, capsys):
        """Force-resolve with 50+ char note bypasses triage gate."""
        plan = _plan_with_workflow_item(
            triage_complete=False,
            scan_count_at_start=5,
        )
        state = _state_with_scan_count(6)
        saved = _mock_plan_io(monkeypatch, plan)
        _mock_state(monkeypatch, state)

        long_note = "Skipping triage because I manually reviewed all findings in the previous session"
        resolve_mod.cmd_plan_resolve(_args(
            force_resolve=True,
            note=long_note,
            confirm=True,
        ))

        out = capsys.readouterr().out
        assert "WARNING" in out
        assert "Resolved" in out
        assert len(saved) >= 1

    def test_passes_when_triage_complete(self, monkeypatch, capsys):
        """Triage complete + scan ran → resolves normally."""
        plan = _plan_with_workflow_item(
            triage_complete=True,
            scan_count_at_start=5,
        )
        state = _state_with_scan_count(6)
        saved = _mock_plan_io(monkeypatch, plan)
        _mock_state(monkeypatch, state)

        resolve_mod.cmd_plan_resolve(_args())

        out = capsys.readouterr().out
        assert "Resolved" in out
        assert len(saved) >= 1


class TestScanGateBlocksWorkflow:
    """workflow items blocked when no scan has run since plan cycle start."""

    def test_blocked_when_no_scan_this_cycle(self, monkeypatch, capsys):
        plan = _plan_with_workflow_item(
            triage_complete=True,
            scan_count_at_start=5,
        )
        state = _state_with_scan_count(5)
        _mock_plan_io(monkeypatch, plan)
        _mock_state(monkeypatch, state)

        _resolve_expecting_refusal(_args())

        out = capsys.readouterr().out
        assert "no scan has run this cycle" in out
        assert "amussis scan" in out

    def test_passes_when_scan_ran(self, monkeypatch, capsys):
        plan = _plan_with_workflow_item(
            triage_complete=True,
            scan_count_at_start=5,
        )
        state = _state_with_scan_count(6)
        saved = _mock_plan_io(monkeypatch, plan)
        _mock_state(monkeypatch, state)

        resolve_mod.cmd_plan_resolve(_args())

        out = capsys.readouterr().out
        assert "Resolved" in out
        assert len(saved) >= 1

    def test_passes_when_scan_gate_skipped(self, monkeypatch, capsys):
        plan = _plan_with_workflow_item(
            triage_complete=True,
            scan_count_at_start=5,
            scan_gate_skipped=True,
        )
        state = _state_with_scan_count(5)
        saved = _mock_plan_io(monkeypatch, plan)
        _mock_state(monkeypatch, state)

        resolve_mod.cmd_plan_resolve(_args())

        out = capsys.readouterr().out
        assert "Resolved" in out
        assert len(saved) >= 1

    def test_force_resolve_bypasses_scan_gate(self, monkeypatch, capsys):
        plan = _plan_with_workflow_item(
            triage_complete=True,
            scan_count_at_start=5,
        )
        state = _state_with_scan_count(5)
        saved = _mock_plan_io(monkeypatch, plan)
        _mock_state(monkeypatch, state)

        long_note = "Forcing resolution because scan results were already reviewed manually in detail"
        resolve_mod.cmd_plan_resolve(_args(
            force_resolve=True,
            note=long_note,
            confirm=True,
        ))

        out = capsys.readouterr().out
        assert "Resolved" in out
        assert len(saved) >= 1
        force_entries = [
            entry
            for entry in plan["execution_log"]
            if entry.get("action") == "scan_gate_force_skip"
        ]
        assert len(force_entries) == 1
        assert force_entries[0]["issue_ids"] == [WORKFLOW_SCORE_CHECKPOINT_ID]
        assert force_entries[0]["note"] == long_note
        assert force_entries[0]["detail"] == {
            "forced": True,
            "scan_count_at_start": 5,
            "current_scan_count": 5,
        }

    def test_force_resolve_normal_scan_pass_does_not_log_force_skip(
        self, monkeypatch, capsys
    ):
        plan = _plan_with_workflow_item(
            triage_complete=True,
            scan_count_at_start=5,
        )
        state = _state_with_scan_count(6)
        _mock_plan_io(monkeypatch, plan)
        _mock_state(monkeypatch, state)

        resolve_mod.cmd_plan_resolve(
            _args(
                force_resolve=True,
                note="The scan ran this cycle and the operator still supplied a note.",
                confirm=True,
            )
        )

        assert "Resolved" in capsys.readouterr().out
        actions = [entry["action"] for entry in plan["execution_log"]]
        assert "scan_gate_force_skip" not in actions

    def test_force_resolve_skipped_scan_gate_does_not_log_force_skip(
        self, monkeypatch, capsys
    ):
        plan = _plan_with_workflow_item(
            triage_complete=True,
            scan_count_at_start=5,
            scan_gate_skipped=True,
        )
        state = _state_with_scan_count(5)
        _mock_plan_io(monkeypatch, plan)
        _mock_state(monkeypatch, state)

        resolve_mod.cmd_plan_resolve(
            _args(
                force_resolve=True,
                note="The operator already recorded the scan-gate skip manually.",
                confirm=True,
            )
        )

        assert "Resolved" in capsys.readouterr().out
        actions = [entry["action"] for entry in plan["execution_log"]]
        assert "scan_gate_force_skip" not in actions

    def test_no_scan_count_at_start_skips_gate(self, monkeypatch, capsys):
        """When scan_count_at_plan_start is not set, scan gate doesn't apply."""
        plan = _plan_with_workflow_item(
            triage_complete=True,
            scan_count_at_start=None,
        )
        saved = _mock_plan_io(monkeypatch, plan)

        resolve_mod.cmd_plan_resolve(_args())

        out = capsys.readouterr().out
        assert "Resolved" in out
        assert len(saved) >= 1

    def test_create_plan_also_gated(self, monkeypatch, capsys):
        """workflow::create-plan is also behind the scan gate."""
        plan = _plan_with_workflow_item(
            wid=WORKFLOW_CREATE_PLAN_ID,
            triage_complete=True,
            scan_count_at_start=5,
        )
        state = _state_with_scan_count(5)
        _mock_plan_io(monkeypatch, plan)
        _mock_state(monkeypatch, state)

        _resolve_expecting_refusal(_args(patterns=[WORKFLOW_CREATE_PLAN_ID]))

        out = capsys.readouterr().out
        assert "no scan has run this cycle" in out


class TestScanGateCommand:
    """Tests for `amussis plan scan-gate` subcommand."""

    def test_status_blocked(self, monkeypatch, capsys):
        plan = _plan_with_workflow_item(
            triage_complete=True,
            scan_count_at_start=5,
        )
        state = _state_with_scan_count(5)
        _mock_plan_io(monkeypatch, plan)
        _mock_state(monkeypatch, state)

        with pytest.raises(PlanGateBlockedError) as excinfo:
            misc_mod.cmd_plan_scan_gate(_scan_gate_args())

        assert excinfo.value.exit_code == 3
        assert "BLOCKED" in excinfo.value.message
        assert capsys.readouterr().out == ""

    def test_status_passed(self, monkeypatch, capsys):
        plan = _plan_with_workflow_item(
            triage_complete=True,
            scan_count_at_start=5,
        )
        state = _state_with_scan_count(6)
        _mock_plan_io(monkeypatch, plan)
        _mock_state(monkeypatch, state)

        misc_mod.cmd_plan_scan_gate(_scan_gate_args())

        out = capsys.readouterr().out
        assert "PASSED" in out

    def test_status_skipped(self, monkeypatch, capsys):
        plan = _plan_with_workflow_item(
            triage_complete=True,
            scan_count_at_start=5,
            scan_gate_skipped=True,
        )
        state = _state_with_scan_count(5)
        _mock_plan_io(monkeypatch, plan)
        _mock_state(monkeypatch, state)

        misc_mod.cmd_plan_scan_gate(_scan_gate_args())

        out = capsys.readouterr().out
        assert "SKIPPED" in out

    def test_skip_requires_a_note(self, monkeypatch, capsys):
        plan = _plan_with_workflow_item(
            triage_complete=True,
            scan_count_at_start=5,
        )
        state = _state_with_scan_count(5)
        _mock_plan_io(monkeypatch, plan)
        _mock_state(monkeypatch, state)

        with pytest.raises(UsageError) as excinfo:
            misc_mod.cmd_plan_scan_gate(_scan_gate_args(skip=True, note="   "))

        assert excinfo.value.exit_code == 2
        assert "requires --note explaining why" in excinfo.value.message
        assert capsys.readouterr().out == ""

        # Presence-only: a short non-empty note is accepted, no length quota.
        misc_mod.cmd_plan_scan_gate(_scan_gate_args(skip=True, note="too short"))
        assert "satisfied" in capsys.readouterr().out

    def test_skip_with_long_note_succeeds(self, monkeypatch, capsys):
        plan = _plan_with_workflow_item(
            triage_complete=True,
            scan_count_at_start=5,
        )
        state = _state_with_scan_count(5)
        saved = _mock_plan_io(monkeypatch, plan)
        _mock_state(monkeypatch, state)

        long_note = "Skipping scan because I already validated all findings manually in the previous session"
        misc_mod.cmd_plan_scan_gate(_scan_gate_args(skip=True, note=long_note))

        out = capsys.readouterr().out
        assert "satisfied" in out
        assert len(saved) >= 1
        assert saved[-1].get("scan_gate_skipped") is True

    def test_skip_when_already_scanned(self, monkeypatch, capsys):
        plan = _plan_with_workflow_item(
            triage_complete=True,
            scan_count_at_start=5,
        )
        state = _state_with_scan_count(6)
        _mock_plan_io(monkeypatch, plan)
        _mock_state(monkeypatch, state)

        misc_mod.cmd_plan_scan_gate(_scan_gate_args(skip=True, note="x" * 50))

        out = capsys.readouterr().out
        assert "already ran" in out

    def test_no_plan_cycle(self, monkeypatch, capsys):
        plan = empty_plan()
        _mock_plan_io(monkeypatch, plan)

        misc_mod.cmd_plan_scan_gate(_scan_gate_args())

        out = capsys.readouterr().out
        assert "not applicable" in out


class TestScanGateCycleBoundary:
    """A manual waiver satisfies only the cycle in which it was recorded."""

    def test_new_seed_requires_fresh_scan_or_note_and_keeps_audit_history(
        self, set_project_root, monkeypatch, capsys
    ):
        monkeypatch.chdir(set_project_root)
        state_file = set_project_root / ".amussis" / "state.json"
        state = state_mod.empty_state()
        state["last_scan"] = "2026-03-01T00:00:00+00:00"
        state["scan_count"] = 5
        state_mod.save_state(state, state_file)
        save_plan(
            _plan_with_workflow_item(
                triage_complete=True,
                scan_count_at_start=5,
            )
        )
        first_note = (
            "Cycle N skip is justified by manual validation of every current finding."
        )

        misc_mod.cmd_plan_scan_gate(
            _scan_gate_args(skip=True, note=first_note, state=state_file)
        )
        assert load_plan()["scan_gate_skipped"] is True
        misc_mod.cmd_plan_scan_gate(_scan_gate_args(state=state_file))
        assert "SKIPPED" in capsys.readouterr().out

        next_plan = load_plan()
        next_plan["plan_start_scores"] = {"reset": True}
        assert (
            reconcile_mod._seed_plan_start_scores(
                next_plan, state_mod.load_state(state_file)
            )
            is True
        )
        save_plan(next_plan)

        before_refusal = load_plan()
        _resolve_expecting_refusal(_args(state=state_file, lang="python", path="."))
        assert load_plan() == before_refusal
        assert "scan_gate_skipped" not in load_plan()

        second_note = (
            "Cycle N+1 skip follows another complete manual review without a rescan."
        )
        misc_mod.cmd_plan_scan_gate(
            _scan_gate_args(skip=True, note=second_note, state=state_file)
        )
        misc_mod.cmd_plan_scan_gate(_scan_gate_args(state=state_file))
        assert "SKIPPED" in capsys.readouterr().out

        scanned_state = state_mod.load_state(state_file)
        scanned_state["scan_count"] = 6
        scanned_state["last_scan"] = "2026-03-02T00:00:00+00:00"
        state_mod.save_state(scanned_state, state_file)
        misc_mod.cmd_plan_scan_gate(_scan_gate_args(state=state_file))
        assert "PASSED" in capsys.readouterr().out

        execution_log = load_plan()["execution_log"]
        skip_notes = [
            entry["note"]
            for entry in execution_log
            if entry["action"] == "scan_gate_skip"
        ]
        assert skip_notes == [first_note, second_note]
        assert not any(
            entry["action"] == "scan_gate_blocked" for entry in execution_log
        )


class TestBothGatesInteraction:
    """Tests for triage + scan gates operating in sequence."""

    def test_triage_blocks_before_scan_gate_checked(self, monkeypatch, capsys):
        """Triage gate fires first — scan gate never checked."""
        plan = _plan_with_workflow_item(
            triage_complete=False,
            scan_count_at_start=5,
        )
        state = _state_with_scan_count(5)
        _mock_plan_io(monkeypatch, plan)
        _mock_state(monkeypatch, state)

        _resolve_expecting_refusal(_args())

        out = capsys.readouterr().out
        assert "triage not complete" in out
        assert "no scan has run" not in out

    def test_both_complete_resolves(self, monkeypatch, capsys):
        """Both triage and scan satisfied → clean resolve."""
        plan = _plan_with_workflow_item(
            triage_complete=True,
            scan_count_at_start=5,
        )
        state = _state_with_scan_count(6)
        saved = _mock_plan_io(monkeypatch, plan)
        _mock_state(monkeypatch, state)

        resolve_mod.cmd_plan_resolve(_args())

        out = capsys.readouterr().out
        assert "Resolved" in out
        assert len(saved) >= 1

    def test_non_gated_workflow_id_bypasses_both(self, monkeypatch, capsys):
        """A non-gated synthetic ID (e.g. triage::observe) isn't affected."""
        plan = empty_plan()
        plan["queue_order"] = ["triage::observe"]

        _mock_plan_io(monkeypatch, plan)

        resolve_mod.cmd_plan_resolve(_args(patterns=["triage::observe"]))

        out = capsys.readouterr().out
        assert "Resolved" in out
