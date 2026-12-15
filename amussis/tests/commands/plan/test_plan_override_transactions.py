"""Regression tests for plan override state/plan transaction boundaries."""

from __future__ import annotations

import argparse
import copy

import pytest

import amussis.engine._plan.persistence as plan_persistence
import amussis.engine._state.persistence as state_persistence
from amussis import state as state_mod
from amussis.app.commands.helpers.command_runtime import CommandRuntime
from amussis.app.commands.plan.override import io as override_io
from amussis.app.commands.plan.override import resolve_cmd as override_resolve
from amussis.app.commands.plan.override import skip as override_skip
from amussis.app.commands.plan.override import resolve_cmd as override_resolve
from amussis.app.commands.plan.override import resolve_workflow as override_resolve_workflow
from amussis.base.exception_sets import CommandError
from amussis.engine.plan_ops import skip_items
from amussis.engine.plan_state import (
    WORKFLOW_CREATE_PLAN_ID,
    empty_plan,
    load_plan,
    save_plan,
)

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
        argparse.Namespace(
            patterns=[pattern],
            attest=_ATTEST,
            note="Configured explicit test execution and verified the completed CI run.",
            confirm=False,
            force_resolve=False,
            state=state_file,
            lang="python",
            path=".",
            exclude=None,
        )
    )

    resolved = state_mod.load_state(state_file)["work_items"][issue_id]
    assert resolved["status"] == "fixed"
    assert resolved["resolved_at"]
    assert resolved["resolution_attestation"]["text"] == _ATTEST
    assert issue_id not in load_plan(state_file)["queue_order"]


def _seed_state() -> tuple[dict, str]:
    state = state_mod.empty_state()
    state["last_scan"] = "2026-03-01T00:00:00+00:00"
    state["scan_count"] = 3
    issue = state_mod.make_issue(
        "review",
        "src/example.py",
        "sample-issue",
        tier=1,
        confidence="high",
        summary="sample",
    )
    issue_id = issue["id"]
    state["work_items"][issue_id] = issue
    return state, issue_id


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

    initial_state, issue_id = _seed_state()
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

    initial_state, issue_id = _seed_state()
    initial_plan = _seed_plan(issue_id)
    state_mod.save_state(initial_state, state_file)
    save_plan(initial_plan, plan_file)

    runtime = CommandRuntime(
        config={},
        state=copy.deepcopy(initial_state),
        state_path=state_file,
    )
    args = argparse.Namespace(
        runtime=runtime,
        patterns=[issue_id],
        reason=None,
        review_after=None,
        permanent=True,
        false_positive=False,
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

    state, first_id = _seed_state()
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
            argparse.Namespace(
                runtime=runtime,
                patterns=[second_id],
                note="Verified the requested item but it is not at the front of the plan queue",
                attest=_ATTEST,
                confirm=False,
                force_resolve=False,
                state=state_file,
                lang=None,
                path=".",
                exclude=None,
            )
        )
    assert excinfo.value.exit_code == 3

    assert "Queue order violation" in capsys.readouterr().out
    state_after = state_mod.load_state(state_file)
    plan_after = load_plan(plan_file)
    assert state_after["work_items"][second_id]["status"] == "open"
    assert plan_after["queue_order"] == before_plan["queue_order"]
    assert plan_after["execution_log"] == before_plan["execution_log"]


def test_resolve_workflow_two_saves_keep_pretransaction_backup(tmp_path) -> None:
    """The second save in one command must not rotate over the first.

    ``plan resolve`` on a gated workflow item injects the triage stages and
    saves, then logs the block and saves again. The first save owns the
    rotation, so ``plan.json.bak`` holds the document the command started
    from. A second rotation replaces it with the injected-stage intermediate,
    which is not a recoverable pre-transaction copy.
    """
    plan = empty_plan()
    plan["queue_order"] = [WORKFLOW_CREATE_PLAN_ID]
    save_plan(plan)
    plan_file = tmp_path / ".amussis" / "state.json"
    before = plan_file.read_bytes()

    args = argparse.Namespace(
        force_resolve=False, state=None, lang=None, path=".", exclude=None
    )
    outcome = override_resolve_workflow.resolve_workflow_patterns(
        args,
        synthetic_ids=[WORKFLOW_CREATE_PLAN_ID],
        real_patterns=[],
        note=None,
    )

    assert outcome.status == "blocked"
    assert plan_file.with_suffix(".json.bak").read_bytes() == before
    written = load_plan(plan_file)
    assert any(issue_id.startswith("triage::") for issue_id in written["queue_order"])
    assert any(
        entry["action"] == "workflow_blocked" for entry in written["execution_log"]
    )
