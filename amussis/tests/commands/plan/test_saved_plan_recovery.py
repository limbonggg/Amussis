"""Recovery tests for saved plan metadata when scan state is missing."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

import amussis.app.commands.plan.queue_render as queue_render_mod
import amussis.app.commands.plan.repair_state as repair_state_mod
import amussis.app.commands.plan.triage.workflow as workflow_mod
from amussis.app.commands.helpers.command_runtime import CommandRuntime
from amussis.base.exception_sets import EXIT_BLOCKED, PlanGateBlockedError
from amussis.engine._state.persistence import load_state
from amussis.engine._state.schema import empty_state


def test_load_state_recovers_runtime_state_from_saved_plan(
    tmp_path: Path,
    capsys,
) -> None:
    """Missing state file should recover current review issues from sibling plan.json."""
    plan = {
        "queue_order": ["review::src/foo.ts::abcd1234"],
        "clusters": {
            "cluster-a": {
                "issue_ids": [],
                "action_steps": [
                    {"title": "Fix", "issue_refs": ["review::src/foo.ts::abcd1234"]},
                ],
                "description": "Recovered cluster",
                "auto": False,
            }
        },
        "epic_triage_meta": {"triage_stages": {"observe": {"report": "done"}}},
        "skipped": {},
    }
    (tmp_path / "plan.json").write_text(json.dumps(plan))

    state = load_state(tmp_path / "state-typescript.json")

    assert "review::src/foo.ts::abcd1234" in state["work_items"]
    assert state["scan_metadata"] == {
        "source": "plan_reconstruction",
        "plan_queue_available": True,
        "reconstructed_issue_count": 1,
    }
    assert "State file missing" in capsys.readouterr().err


def test_saved_plan_recovery_gives_holistic_items_actionable_context(
    tmp_path: Path,
) -> None:
    issue_id = "review::.::holistic::authorization_consistency::ok6"
    plan = {
        "queue_order": [issue_id],
        "clusters": {},
        "epic_triage_meta": {"triage_stages": {"observe": {"report": "done"}}},
        "skipped": {},
    }
    (tmp_path / "plan.json").write_text(json.dumps(plan))

    state = load_state(tmp_path / "state-typescript.json")

    item = state["work_items"][issue_id]
    assert item["summary"] != issue_id
    assert item["summary"] == (
        "Recovered holistic review item for authorization consistency: ok6"
    )
    assert item["detail"]["dimension"] == "authorization_consistency"
    assert item["detail"]["recovered_from_plan"] is True
    assert item["detail"]["evidence"]
    assert "Re-run or re-import" in item["detail"]["suggestion"]


def test_load_state_drops_stale_reconstructed_state_without_live_plan(tmp_path: Path) -> None:
    """Persisted plan-derived state should clear when the live plan disappears."""
    state = empty_state()
    state["work_items"] = {
        "review::src/foo.ts::abcd1234": {
            "id": "review::src/foo.ts::abcd1234",
            "status": "open",
            "tier": 2,
        }
    }
    state["scan_metadata"] = {
        "source": "plan_reconstruction",
        "plan_queue_available": True,
        "reconstructed_issue_count": 1,
    }
    (tmp_path / "state-typescript.json").write_text(json.dumps(state))

    loaded = load_state(tmp_path / "state-typescript.json")

    assert loaded["issues"] == {}
    assert loaded["scan_metadata"]["source"] == "empty"


def test_load_state_keeps_existing_state_when_saved_plan_load_is_degraded(
    monkeypatch,
    tmp_path: Path,
) -> None:
    """State recovery should treat saved-plan load failures as degraded, not silently rebuild."""
    state = empty_state()
    state["work_items"] = {
        "review::src/foo.ts::abcd1234": {
            "id": "review::src/foo.ts::abcd1234",
            "status": "open",
            "tier": 2,
        }
    }
    state_path = tmp_path / "state-typescript.json"
    state_path.write_text(json.dumps(state))
    (tmp_path / "plan.json").write_text("{}")

    monkeypatch.setattr(
        "amussis.engine._state.persistence.load_plan_state",
        lambda _path: (_ for _ in ()).throw(OSError("boom")),
    )

    loaded = load_state(state_path)

    assert "review::src/foo.ts::abcd1234" in loaded["issues"]
    assert loaded["issues"]["review::src/foo.ts::abcd1234"]["status"] == "open"
    assert loaded["scan_metadata"]["source"] == "empty"


def test_cmd_plan_queue_uses_recovered_runtime_state(monkeypatch, capsys) -> None:
    """Queue rendering should continue when runtime already carries recovered state."""
    captured_states: list[dict] = []
    plan = {
        "queue_order": ["review::src/foo.ts::abcd1234"],
        "clusters": {},
        "epic_triage_meta": {"triage_stages": {"observe": {"report": "done"}}},
        "skipped": {},
    }
    recovered_state = {
        "issues": {
            "review::src/foo.ts::abcd1234": {
                "id": "review::src/foo.ts::abcd1234",
                "status": "open",
                "detector": "review",
                "file": "src/foo.ts",
                "summary": "review::src/foo.ts::abcd1234",
                "confidence": "medium",
                "tier": 2,
                "detail": {"dimension": "unknown", "recovered_from_plan": True},
            }
        },
        "last_scan": None,
        "scan_metadata": {
            "source": "plan_reconstruction",
            "plan_queue_available": True,
            "reconstructed_issue_count": 1,
        },
    }

    monkeypatch.setattr(
        queue_render_mod,
        "command_runtime",
        lambda _args: CommandRuntime(config={}, state=recovered_state, state_path=None),
    )
    monkeypatch.setattr(queue_render_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(queue_render_mod, "print_triage_guardrail_info", lambda **_kw: None)

    def _fake_build_execution_queue(state, *, options=None):
        del options
        captured_states.append(state)
        return {"items": [], "total": 0, "grouped": {}, "new_ids": set()}

    monkeypatch.setattr(queue_render_mod, "build_execution_queue", _fake_build_execution_queue)

    args = argparse.Namespace(top=30, cluster=None, include_skipped=False, sort="priority")
    queue_render_mod.cmd_plan_queue(args)

    capsys.readouterr()
    assert captured_states
    assert "review::src/foo.ts::abcd1234" in captured_states[0]["issues"]


def test_run_triage_workflow_uses_recovered_runtime_state(monkeypatch, capsys) -> None:
    """Triage workflow should proceed when runtime already carries recovered state."""
    calls: list[dict] = []
    scan_gate_calls: list[dict] = []
    recovered_state = {
        "issues": {
            "review::src/foo.ts::abcd1234": {
                "id": "review::src/foo.ts::abcd1234",
                "status": "open",
                "detector": "review",
                "file": "src/foo.ts",
                "summary": "review::src/foo.ts::abcd1234",
                "confidence": "medium",
                "tier": 2,
                "detail": {"dimension": "unknown", "recovered_from_plan": True},
            }
        },
        "last_scan": None,
        "scan_metadata": {
            "source": "plan_reconstruction",
            "plan_queue_available": True,
            "reconstructed_issue_count": 1,
        },
    }

    class _Services:
        @staticmethod
        def command_runtime(_args):
            return CommandRuntime(
                config={},
                state=recovered_state,
                state_path=None,
            )

    monkeypatch.setattr(
        workflow_mod,
        "cmd_triage_dashboard",
        lambda args, services=None: calls.append(services.command_runtime(args).state),
    )

    workflow_mod.run_triage_workflow(
        argparse.Namespace(
            stage_prompt=None,
            run_stages=False,
            start=False,
            confirm=None,
            complete=False,
            confirm_existing=False,
            stage=None,
            dry_run=False,
        ),
        services=_Services(),
        require_issue_inventory_fn=lambda state: scan_gate_calls.append(state) or True,
    )

    assert scan_gate_calls
    assert scan_gate_calls[0] is recovered_state
    assert calls
    assert "review::src/foo.ts::abcd1234" in calls[0]["issues"]


def test_cmd_plan_repair_state_rebuilds_persisted_state(
    monkeypatch,
    tmp_path: Path,
    capsys,
) -> None:
    """Repair command should write canonical reconstructed state to disk."""
    plan = {
        "queue_order": ["review::src/foo.ts::abcd1234"],
        "clusters": {},
        "epic_triage_meta": {"triage_stages": {"observe": {"report": "done"}}},
        "skipped": {},
    }
    (tmp_path / "plan.json").write_text(json.dumps(plan))

    runtime = CommandRuntime(
        config={},
        state=empty_state(),
        state_path=tmp_path / "state-typescript.json",
    )
    monkeypatch.setattr(repair_state_mod, "command_runtime", lambda _args: runtime)

    repair_state_mod.cmd_plan_repair_state(argparse.Namespace())

    repaired = json.loads((tmp_path / "state-typescript.json").read_text())
    assert repaired["scan_metadata"] == {
        "source": "plan_reconstruction",
        "plan_queue_available": True,
        "reconstructed_issue_count": 1,
    }
    assert "review::src/foo.ts::abcd1234" in repaired["work_items"]
    assert "Rebuilt state-typescript.json from plan.json" in capsys.readouterr().out


def test_cmd_plan_repair_state_restores_skips_into_scan_backed_state(
    monkeypatch,
    tmp_path: Path,
    capsys,
) -> None:
    """Repair should restore surviving plan skip dispositions after a scan overwrote state."""
    skipped_id = "security::src/order.rs::security::hardcoded_secret_name"
    plan = {
        "queue_order": [],
        "clusters": {},
        "epic_triage_meta": {"triage_stages": {"observe": {"report": "done"}}},
        "skipped": {
            skipped_id: {
                "issue_id": skipped_id,
                "kind": "permanent",
                "note": "Known generated fixture",
                "attestation": "reviewed and not gaming",
            }
        },
    }
    (tmp_path / "plan.json").write_text(json.dumps(plan))
    state = empty_state()
    state["scan_metadata"] = {"source": "scan"}
    state["scan_count"] = 3
    runtime = CommandRuntime(
        config={},
        state=state,
        state_path=tmp_path / "state-rust.json",
    )
    monkeypatch.setattr(repair_state_mod, "command_runtime", lambda _args: runtime)

    repair_state_mod.cmd_plan_repair_state(argparse.Namespace())

    repaired = json.loads((tmp_path / "state-rust.json").read_text())
    item = repaired["work_items"][skipped_id]
    assert item["status"] == "wontfix"
    assert item["note"] == "Known generated fixture"
    assert item["detail"]["recovered_skip_kind"] == "permanent"
    assert "Restored 1 plan skip disposition" in capsys.readouterr().out


def test_cmd_plan_repair_state_restores_false_positive_skip(
    monkeypatch,
    tmp_path: Path,
) -> None:
    skipped_id = "review::.::holistic::api_surface::ok2"
    plan = {
        "queue_order": [],
        "clusters": {},
        "epic_triage_meta": {"triage_stages": {"observe": {"report": "done"}}},
        "skipped": {
            skipped_id: {
                "issue_id": skipped_id,
                "kind": "false_positive",
                "reason": "Observe sampling marked it exaggerated",
                "attestation": "reviewed and not gaming",
            }
        },
    }
    (tmp_path / "plan.json").write_text(json.dumps(plan))
    state = empty_state()
    state["scan_metadata"] = {"source": "scan"}
    runtime = CommandRuntime(
        config={},
        state=state,
        state_path=tmp_path / "state-typescript.json",
    )
    monkeypatch.setattr(repair_state_mod, "command_runtime", lambda _args: runtime)

    repair_state_mod.cmd_plan_repair_state(argparse.Namespace())

    repaired = json.loads((tmp_path / "state-typescript.json").read_text())
    item = repaired["work_items"][skipped_id]
    assert item["status"] == "false_positive"
    assert item["summary"] != skipped_id
    assert item["detail"]["dimension"] == "api_surface"


def _repair_runtime(monkeypatch, tmp_path: Path, state: dict) -> Path:
    state_path = tmp_path / "state-python.json"
    runtime = CommandRuntime(config={}, state=state, state_path=state_path)
    monkeypatch.setattr(repair_state_mod, "command_runtime", lambda _args: runtime)
    return state_path


def test_cmd_plan_repair_state_without_a_plan_refuses_nonzero(tmp_path: Path, monkeypatch) -> None:
    """Nothing to repair is not a success.

    The command used to print a yellow note and ``return``, so exit 0 told every
    wrapper — a CI step, an agent loop — that state had been recovered, and
    nothing downstream could tell "repaired" from "there was no plan at all".
    """
    _repair_runtime(monkeypatch, tmp_path, empty_state())

    with pytest.raises(PlanGateBlockedError) as excinfo:
        repair_state_mod.cmd_plan_repair_state(argparse.Namespace())

    assert excinfo.value.exit_code == EXIT_BLOCKED
    assert excinfo.value.code == "blocked"
    # The remedy names the commands that would create a repair source.
    assert "amussis scan" in excinfo.value.message
    assert "amussis plan" in excinfo.value.message
    assert excinfo.value.details["plan_exists"] is False


def test_cmd_plan_repair_state_with_an_intact_scan_refuses_nonzero(
    tmp_path: Path, monkeypatch
) -> None:
    """A state that was never damaged says so, instead of echoing a vague note."""
    (tmp_path / "plan.json").write_text(json.dumps({"queue_order": [], "skipped": {}}))
    state = empty_state()
    # `scan_source` reports "scan" from a real scan timestamp, not from the
    # metadata field alone, so the fixture has to look like a finished scan.
    state["last_scan"] = "2026-01-01T00:00:00Z"
    state["scan_metadata"] = {"source": "scan"}
    _repair_runtime(monkeypatch, tmp_path, state)

    with pytest.raises(PlanGateBlockedError) as excinfo:
        repair_state_mod.cmd_plan_repair_state(argparse.Namespace())

    assert excinfo.value.exit_code == EXIT_BLOCKED
    assert "backed by a current scan" in excinfo.value.message
    assert "amussis status" in excinfo.value.message
    assert excinfo.value.details["scan_source"] == "scan"
    assert excinfo.value.details["plan_exists"] is True


def test_cmd_plan_repair_state_leaves_untouched_state_on_refusal(
    tmp_path: Path, monkeypatch
) -> None:
    """A refused repair writes nothing: the state file survives byte-identical."""
    state_path = _repair_runtime(monkeypatch, tmp_path, empty_state())
    state_path.write_text('{"scan_count": 0}\n', encoding="utf-8")
    before = state_path.read_text(encoding="utf-8")

    with pytest.raises(PlanGateBlockedError):
        repair_state_mod.cmd_plan_repair_state(argparse.Namespace())

    assert state_path.read_text(encoding="utf-8") == before
