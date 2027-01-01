"""Regression tests for plan override state/plan transaction boundaries."""

from __future__ import annotations

import copy

import pytest

import amussis.engine._plan.persistence as plan_persistence
import amussis.engine._state.persistence as state_persistence
from amussis import state as state_mod
from amussis.app.commands.helpers.command_runtime import CommandRuntime
from amussis.app.commands.plan.override import io as override_io
from amussis.app.commands.plan.override import resolve_cmd as override_resolve
from amussis.app.commands.plan.override import skip as override_skip
from amussis.app.commands.plan.override import resolve_workflow as override_resolve_workflow
from amussis.base.exception_sets import CommandError
from amussis.engine.plan_ops import skip_items
from amussis.engine.plan_state import (
    WORKFLOW_CREATE_PLAN_ID,
    WORKFLOW_SCORE_CHECKPOINT_ID,
    empty_plan,
    load_plan,
    save_plan,
)
from amussis.tests.commands.plan._plan_command_helpers import (
    resolve_namespace,
    seed_open_review_state,
    skip_namespace,
)
from amussis.tests.commands.plan._plan_workflow_helpers import workflow_resolve_args

_ATTEST = "I have actually reviewed this and I am not gaming the score."


@pytest.mark.parametrize("pattern", ["strategy::verify-ci", "strategy::*"])
def test_resolving_strategy_persists_fixed_status(
    set_project_root, monkeypatch, pattern
) -> None:
    monkeypatch.chdir(set_project_root)
    state_file = set_project_root / ".amussis" / "state-python.json"
    issue_id = "strategy::verify-ci"
    state = state_mod.empty_state()
    state["last_scan"] = "2026-03-01T00:00:00+00:00"
    state["scan_count"] = 3
    state["work_items"][issue_id] = {
        "id": issue_id,
        "status": "open",
        "detector": "strategy",
        "tier": 2,
        "summary": "Verify CI executes tests",
        "file": "",
        "confidence": "high",
        "detail": {},
    }
    state_mod.save_state(state, state_file)
    save_plan(_seed_plan(issue_id), state_file)

    override_resolve.cmd_plan_resolve(
        resolve_namespace(
            [pattern],
            attest=_ATTEST,
            note="Configured explicit test execution and verified the completed CI run.",
            state=state_file,
            lang="python",
        )
    )

    resolved = state_mod.load_state(state_file)["work_items"][issue_id]
    assert resolved["status"] == "fixed"
    assert resolved["resolved_at"]
    assert resolved["resolution_attestation"]["text"] == _ATTEST
    assert issue_id not in load_plan(state_file)["queue_order"]


def _seed_plan(issue_id: str) -> dict:
    plan = empty_plan()
    plan["queue_order"] = [issue_id]
    return plan


def test_plan_state_transaction_rolls_back_on_plan_write_failure(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state_file = tmp_path / "state.json"
    plan_file = state_file

    initial_state, issue_id = seed_open_review_state()
    initial_plan = _seed_plan(issue_id)
    state_mod.save_state(initial_state, state_file)
    save_plan(initial_plan, plan_file)
    before_state = state_file.read_text()
    before_plan = plan_file.read_text()

    def _mutate(state, plan):
        state_mod.resolve_issues(
            state,
            issue_id,
            "wontfix",
            note="intentional debt",
            attestation=_ATTEST,
        )
        skip_items(
            plan,
            [issue_id],
            kind="permanent",
            note="intentional debt",
            attestation=_ATTEST,
        )
        return "committed"

    def _boom(*_args, **_kwargs):
        raise OSError("simulated plan write failure")

    monkeypatch.setattr(state_persistence, "safe_write_text", _boom)
    with pytest.raises(CommandError) as excinfo:
        override_io.plan_state_transaction(
            _mutate,
            state_path=state_file,
            plan_path=plan_file,
        )
    assert isinstance(excinfo.value.__cause__, OSError)

    assert state_file.read_text() == before_state
    assert plan_file.read_text() == before_plan


def test_cmd_plan_skip_permanent_rollback_when_plan_write_fails(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state_file = tmp_path / "state.json"
    plan_file = tmp_path / "plan.json"

    initial_state, issue_id = seed_open_review_state()
    initial_plan = _seed_plan(issue_id)
    state_mod.save_state(initial_state, state_file)
    save_plan(initial_plan, plan_file)

    runtime = CommandRuntime(
        config={},
        state=copy.deepcopy(initial_state),
        state_path=state_file,
    )
    args = skip_namespace(
        [issue_id],
        runtime=runtime,
        permanent=True,
        note="intentional debt",
        attest=_ATTEST,
    )

    monkeypatch.setattr(
        override_skip, "resolve_ids_from_patterns", lambda *_a, **_k: [issue_id]
    )

    def _boom(*_args, **_kwargs):
        raise OSError("simulated plan write failure")

    monkeypatch.setattr(state_persistence, "safe_write_text", _boom)

    with pytest.raises(CommandError) as excinfo:
        override_skip.cmd_plan_skip(args)
    assert isinstance(excinfo.value.__cause__, OSError)

    state_after = state_mod.load_state(state_file)
    plan_after = load_plan(plan_file)
    assert state_after["issues"][issue_id]["status"] == "open"
    assert plan_after.get("queue_order", []) == [issue_id]
    assert plan_after.get("skipped", {}) == {}


def test_cmd_plan_resolve_out_of_order_keeps_state_and_plan_unchanged(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
) -> None:
    state_file = tmp_path / "state.json"
    plan_file = tmp_path / "plan.json"

    state, first_id = seed_open_review_state()
    second = state_mod.make_issue(
        "review",
        "src/example.py",
        "second-sample-issue",
        tier=1,
        confidence="high",
        summary="second sample",
    )
    second_id = second["id"]
    state["work_items"][second_id] = second
    plan = _seed_plan(first_id)
    plan["queue_order"] = [first_id, second_id]
    state_mod.save_state(state, state_file)
    save_plan(plan, plan_file)
    before_plan = load_plan(plan_file)
    monkeypatch.setattr(plan_persistence.locking, "PLAN_FILE", plan_file)

    runtime = CommandRuntime(
        config={},
        state=copy.deepcopy(state),
        state_path=state_file,
    )
    with pytest.raises(CommandError) as excinfo:
        override_resolve.cmd_plan_resolve(
            resolve_namespace(
                [second_id],
                runtime=runtime,
                note="Verified the requested item but it is not at the front of the plan queue",
                attest=_ATTEST,
                state=state_file,
            )
        )
    assert excinfo.value.exit_code == 3

    assert "Queue order violation" in capsys.readouterr().out
    state_after = state_mod.load_state(state_file)
    plan_after = load_plan(plan_file)
    assert state_after["work_items"][second_id]["status"] == "open"
    assert plan_after["queue_order"] == before_plan["queue_order"]
    assert plan_after["execution_log"] == before_plan["execution_log"]


def test_resolve_workflow_refusal_leaves_plan_and_backup_untouched(tmp_path) -> None:
    plan = empty_plan()
    plan["queue_order"] = [WORKFLOW_CREATE_PLAN_ID]
    save_plan(plan)
    plan_file = tmp_path / ".amussis" / "state.json"
    before = plan_file.read_bytes()
    plan_file.with_suffix(".json.lock").unlink(missing_ok=True)

    outcome = override_resolve_workflow.resolve_workflow_patterns(
        workflow_resolve_args(),
        synthetic_ids=[WORKFLOW_CREATE_PLAN_ID],
        real_patterns=[],
        note=None,
    )

    assert outcome.status == "blocked"
    assert outcome.save_transaction is None
    assert plan_file.read_bytes() == before
    assert not plan_file.with_suffix(".json.bak").exists()
    assert not plan_file.with_suffix(".json.lock").exists()


def test_resolve_workflow_two_saves_keep_pretransaction_backup(
    tmp_path, monkeypatch
) -> None:
    """A permitted workflow save plus reconcile keeps the pre-command backup.

    The force-skip audit entry belongs to the authorized locked mutation, not
    a pre-lock save; the transaction still rotates ``.bak`` once and the later
    reconcile save joins the same ledger with ``rotate_backup=False``.
    """
    plan = empty_plan()
    plan["queue_order"] = [WORKFLOW_CREATE_PLAN_ID]
    save_plan(plan)
    plan_file = tmp_path / ".amussis" / "state.json"
    before = plan_file.read_bytes()
    saves: list[dict] = []
    real_save = override_resolve_workflow.save_plan

    def _record_save(written, *args, **kwargs):
        saves.append(dict(kwargs))
        real_save(written, *args, **kwargs)

    monkeypatch.setattr(override_resolve_workflow, "save_plan", _record_save)
    note = "Reviewed the workflow state and am explicitly skipping triage."
    args = workflow_resolve_args(force_resolve=True, note=note)
    outcome = override_resolve_workflow.resolve_workflow_patterns(
        args,
        synthetic_ids=[WORKFLOW_CREATE_PLAN_ID],
        real_patterns=[],
        note=note,
    )

    assert outcome.status == "handled"
    assert len(saves) >= 2
    assert saves[0].get("rotate_backup") is True
    assert all(save.get("rotate_backup") is False for save in saves[1:])
    assert plan_file.with_suffix(".json.bak").read_bytes() == before
    written = load_plan(plan_file)
    assert not any(issue_id.startswith("triage::") for issue_id in written["queue_order"])
    actions = [entry["action"] for entry in written["execution_log"]]
    assert "workflow_force_skip" in actions
    assert "done" in actions


def test_resolve_workflow_forced_scan_gate_audits_and_keeps_backup(
    tmp_path, monkeypatch
) -> None:
    """A permitted forced scan-gate resolution logs once and rotates ``.bak``."""
    monkeypatch.chdir(tmp_path)
    plan = empty_plan()
    plan["queue_order"] = [WORKFLOW_SCORE_CHECKPOINT_ID]
    plan["epic_triage_meta"] = {
        "triage_stages": {},
        "last_completed_at": "2026-03-01T00:00:00+00:00",
    }
    plan["scan_count_at_plan_start"] = 3
    state_file = tmp_path / ".amussis" / "state.json"
    state = state_mod.empty_state()
    state["scan_count"] = 3
    state["last_scan"] = "2026-03-01T00:00:00+00:00"
    state_mod.save_state(state, state_file)
    save_plan(plan, state_file, rotate_backup=False)
    before = state_file.read_bytes()
    note = "Reviewed the scan gate manually and am explicitly skipping it."
    args = workflow_resolve_args(force_resolve=True, note=note, state=state_file)

    outcome = override_resolve_workflow.resolve_workflow_patterns(
        args,
        synthetic_ids=[WORKFLOW_SCORE_CHECKPOINT_ID],
        real_patterns=[],
        note=note,
    )

    assert outcome.status == "handled"
    assert state_file.with_suffix(".json.bak").read_bytes() == before
    written = load_plan(state_file)
    assert WORKFLOW_SCORE_CHECKPOINT_ID not in written["queue_order"]
    force_entries = [
        entry
        for entry in written["execution_log"]
        if entry["action"] == "scan_gate_force_skip"
    ]
    assert len(force_entries) == 1
    assert force_entries[0]["issue_ids"] == [WORKFLOW_SCORE_CHECKPOINT_ID]
    assert force_entries[0]["note"] == note
    assert force_entries[0]["detail"] == {
        "forced": True,
        "scan_count_at_start": 3,
        "current_scan_count": 3,
    }
    assert "done" in [entry["action"] for entry in written["execution_log"]]
