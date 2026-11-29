"""Command-level coverage: a corrupt protection record refuses enforcement.

The accessor-level contract lives in ``tests/engine/test_protection_gate.py``;
these tests pin the behaviour the user sees: ``plan skip``/``resolve``/
``reopen`` and the bulk ``resolve`` path all refuse — loudly and before any
state or plan mutation — when ``epic_triage_meta`` or
``protected_review_issue_ids`` is persisted in an unreadable shape.
"""

from __future__ import annotations

import argparse
import copy
import json
from types import SimpleNamespace

import pytest

from amussis import state as state_mod
from amussis.app.commands.helpers.command_runtime import CommandRuntime
from amussis.app.commands.plan.override import misc as override_misc_mod
from amussis.app.commands.plan.override import resolve_cmd as override_resolve
from amussis.app.commands.plan.override import resolve_helpers as override_resolve_helpers
from amussis.app.commands.plan.override import skip as override_skip
from amussis.app.commands.resolve import apply as resolve_apply
from amussis.app.commands.resolve.plan_load import ResolvePlanAccess
from amussis.base.exception_sets import PlanGateBlockedError
from amussis.engine.plan_state import empty_plan, load_plan, save_plan

_ATTEST = "I have actually reviewed this and I am not gaming the score."
_NOTE = "Verified the requested item against its recorded evidence."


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


def _corrupt_plan(issue_id: str) -> dict:
    plan = empty_plan()
    plan["queue_order"] = [issue_id]
    # Persisted as a non-list: protection state is unknowable, so enforcement
    # must refuse rather than treat the set as empty.
    plan["epic_triage_meta"] = {"protected_review_issue_ids": "corrupt"}
    return plan


def test_cmd_plan_skip_refuses_on_corrupt_protection_record(
    tmp_path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    state_file = tmp_path / "state.json"
    plan_file = tmp_path / "plan.json"
    initial_state, issue_id = _seed_state()
    state_mod.save_state(initial_state, state_file)
    save_plan(_corrupt_plan(issue_id), plan_file)

    runtime = CommandRuntime(
        config={},
        state=copy.deepcopy(initial_state),
        state_path=state_file,
    )
    with pytest.raises(PlanGateBlockedError) as excinfo:
        override_skip.cmd_plan_skip(
            argparse.Namespace(
                runtime=runtime,
                patterns=[issue_id],
                reason=None,
                review_after=None,
                permanent=True,
                false_positive=False,
                note="intentional debt",
                attest=_ATTEST,
                confirm=True,
            )
        )

    # The refusal is a gate (3), carried on stderr via the exception message;
    # stdout stays empty so it is not mistaken for a successful skip.
    assert excinfo.value.exit_code == 3
    assert "Cannot skip protected review item(s)" in excinfo.value.message
    assert "protected_review_issue_ids" in excinfo.value.message
    assert capsys.readouterr().out == ""
    # Nothing was skipped: neither the state status nor the plan containers.
    assert state_mod.load_state(state_file)["work_items"][issue_id]["status"] == "open"
    assert load_plan(plan_file)["skipped"] == {}


def test_cmd_plan_resolve_refuses_on_corrupt_protection_record(
    tmp_path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    state_file = tmp_path / "state.json"
    plan_file = tmp_path / "plan.json"
    initial_state, issue_id = _seed_state()
    state_mod.save_state(initial_state, state_file)
    save_plan(_corrupt_plan(issue_id), plan_file)

    runtime = CommandRuntime(
        config={},
        state=copy.deepcopy(initial_state),
        state_path=state_file,
    )
    monkeypatch.setattr(
        override_resolve, "command_runtime", lambda _args: runtime
    )
    monkeypatch.setattr(
        override_resolve,
        "load_plan",
        lambda: load_plan(plan_file),
    )
    monkeypatch.setattr(
        override_resolve,
        "check_cluster_guard",
        lambda *_a, **_k: False,
    )
    monkeypatch.setattr(
        override_resolve_helpers,
        "resolve_ids_from_patterns",
        lambda *_a, **_k: [issue_id],
    )
    with pytest.raises(PlanGateBlockedError) as excinfo:
        override_resolve.cmd_plan_resolve(
            argparse.Namespace(
                patterns=[issue_id],
                attest=_ATTEST,
                note=_NOTE,
                confirm=False,
                force_resolve=False,
                state=state_file,
                lang="python",
                path=".",
                exclude=None,
            )
        )

    assert excinfo.value.exit_code == 3
    assert "Cannot resolve protected review item(s)" in excinfo.value.message
    assert "protected_review_issue_ids" in excinfo.value.message
    assert capsys.readouterr().out == ""
    assert state_mod.load_state(state_file)["work_items"][issue_id]["status"] == "open"


def test_cmd_plan_reopen_refuses_on_corrupt_protection_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state_data = {
        "work_items": {"held": {"id": "held", "status": "fixed", "detector": "review"}},
    }
    plan = {"epic_triage_meta": {"protected_review_issue_ids": "corrupt"}}

    monkeypatch.setattr(
        override_misc_mod, "state_path", lambda _args: "state.json"
    )
    monkeypatch.setattr(override_misc_mod, "load_state", lambda _path: state_data)
    monkeypatch.setattr(
        override_misc_mod,
        "_plan_file_for_state",
        lambda _path: "plan.json",
    )
    monkeypatch.setattr(
        override_misc_mod,
        "resolve_issues",
        lambda _state, _pattern, _status: ["held"],
    )

    def _transaction(fn, **_kwargs):
        # Mirrors plan_state_transaction: run the body; if it raises, nothing
        # (in-memory or on disk) is committed.
        return fn(state_data, plan)

    monkeypatch.setattr(override_misc_mod, "plan_state_transaction", _transaction)

    with pytest.raises(PlanGateBlockedError):
        override_misc_mod.cmd_plan_reopen(argparse.Namespace(patterns=["held"]))

    # The reopen wrote nothing: the corrupt record must not unqueue anything.
    assert "queue_order" not in plan


def test_resolve_all_patterns_refuses_on_corrupt_protection_record() -> None:
    plan = _corrupt_plan("anything")
    access = ResolvePlanAccess(
        plan=plan,
        degraded=False,
        error_kind=None,
        warning_state=SimpleNamespace(),
    )
    args = argparse.Namespace(
        patterns=["anything"], status="fixed", note=_NOTE, attest=_ATTEST
    )

    with pytest.raises(PlanGateBlockedError):
        resolve_apply._resolve_all_patterns(
            {}, args, attestation=_ATTEST, plan_access=access
        )


def test_a_degraded_load_still_holds_the_protected_ids_against_skip(
    tmp_path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """A plan that fails validation must not lose the user's holds.

    The salvage in ``resolve_plan_load_status`` is the only thing standing
    between an unrelated schema fault and a silent wipe of every protection:
    the rejected payload is replaced by ``empty_plan()``, and an empty record
    reads as "protect nothing", which is precisely the state the gate exists
    to prevent. So this test goes through ``plan skip`` — the command, not the
    loader — because that is where a wiring mistake would hide.
    """
    state_file = tmp_path / "state.json"
    plan_file = tmp_path / "plan.json"
    initial_state, issue_id = _seed_state()
    state_mod.save_state(initial_state, state_file)

    # Well-formed protection, plus one unrelated invariant violation: the same
    # id may not sit in both queue_order and skipped. Written as raw JSON
    # because `save_plan` validates, and the point is a plan that reached disk
    # in a shape the loader must reject.
    plan = empty_plan()
    plan["queue_order"] = [issue_id]
    plan["skipped"] = {issue_id: {"kind": "intentional_debt"}}
    plan["epic_triage_meta"] = {"protected_review_issue_ids": [issue_id]}
    plan_file.write_text(json.dumps(plan))

    # The load degrades rather than raising, and carries the record out.
    loaded = load_plan(plan_file)
    assert loaded["queue_order"] == [], "a rejected payload must not half-load"
    assert loaded["epic_triage_meta"] == {
        "protected_review_issue_ids": [issue_id]
    }

    runtime = CommandRuntime(
        config={},
        state=copy.deepcopy(initial_state),
        state_path=state_file,
    )
    monkeypatch.setattr(
        override_skip, "resolve_ids_from_patterns", lambda *_a, **_k: [issue_id]
    )

    with pytest.raises(PlanGateBlockedError) as excinfo:
        override_skip.cmd_plan_skip(
            argparse.Namespace(
                runtime=runtime,
                patterns=[issue_id],
                reason=None,
                review_after=None,
                permanent=True,
                false_positive=False,
                note="intentional debt",
                attest=_ATTEST,
                confirm=True,
            )
        )

    assert excinfo.value.exit_code == 3
    assert issue_id in excinfo.value.message
    assert capsys.readouterr().out == ""
    assert state_mod.load_state(state_file)["work_items"][issue_id]["status"] == "open"


def test_cmd_plan_skip_refuses_protected_review_id(
    tmp_path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """A protected review id is a gate refusal: rc 3, stdout empty, plan
    untouched. The old print-and-return exited 0 with a red line on stdout."""
    state_file = tmp_path / "state.json"
    plan_file = tmp_path / "plan.json"
    initial_state, issue_id = _seed_state()
    state_mod.save_state(initial_state, state_file)

    plan = empty_plan()
    plan["queue_order"] = [issue_id]
    plan["epic_triage_meta"] = {"protected_review_issue_ids": [issue_id]}
    save_plan(plan, plan_file)

    runtime = CommandRuntime(
        config={},
        state=copy.deepcopy(initial_state),
        state_path=state_file,
    )
    monkeypatch.setattr(
        override_skip, "resolve_ids_from_patterns", lambda *_a, **_k: [issue_id]
    )

    with pytest.raises(PlanGateBlockedError) as excinfo:
        override_skip.cmd_plan_skip(
            argparse.Namespace(
                runtime=runtime,
                patterns=[issue_id],
                reason=None,
                review_after=None,
                permanent=True,
                false_positive=False,
                note="intentional debt",
                attest=_ATTEST,
                confirm=True,
            )
        )

    assert excinfo.value.exit_code == 3
    assert issue_id in excinfo.value.message
    assert capsys.readouterr().out == ""
    assert state_mod.load_state(state_file)["work_items"][issue_id]["status"] == "open"
    assert load_plan(plan_file)["skipped"] == {}


def test_cmd_plan_skip_corrupt_protection_payload_is_gate_refusal(
    tmp_path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """Corrupt protection payload -> rc 3 (not the old exit 0 + stdout line)."""
    state_file = tmp_path / "state.json"
    plan_file = tmp_path / "plan.json"
    initial_state, issue_id = _seed_state()
    state_mod.save_state(initial_state, state_file)
    save_plan(_corrupt_plan(issue_id), plan_file)

    runtime = CommandRuntime(
        config={},
        state=copy.deepcopy(initial_state),
        state_path=state_file,
    )
    monkeypatch.setattr(
        override_skip, "resolve_ids_from_patterns", lambda *_a, **_k: [issue_id]
    )

    with pytest.raises(PlanGateBlockedError) as excinfo:
        override_skip.cmd_plan_skip(
            argparse.Namespace(
                runtime=runtime,
                patterns=[issue_id],
                reason=None,
                review_after=None,
                permanent=True,
                false_positive=False,
                note="intentional debt",
                attest=_ATTEST,
                confirm=True,
            )
        )

    assert excinfo.value.exit_code == 3
    assert "protected_review_issue_ids" in excinfo.value.message
    assert capsys.readouterr().out == ""
    assert state_mod.load_state(state_file)["work_items"][issue_id]["status"] == "open"
