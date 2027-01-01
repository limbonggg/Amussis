"""Locked-state plan expansion for resolve protection and cluster resolution.

``cmd_resolve`` loads the living plan before the state lock for degraded-mode
warnings. The mutator runs with the state document held under the lock, and
that document embeds the authoritative plan: a concurrent ``plan protect`` or
cluster edit is visible there and not in the pre-lock snapshot. Both the
protected-target refusal and cluster-name expansion must read that locked
copy.
"""

from __future__ import annotations

import argparse
import copy
from pathlib import Path

import pytest

from amussis.app.commands.resolve import cmd as resolve_cmd_mod
from amussis.app.commands.resolve.apply import _resolve_all_patterns
from amussis.app.commands.resolve.cmd import (
    _refuse_protected_targets,
    _run_guards,
    cmd_resolve_atomic,
    preflight_real_resolve,
)
from amussis.engine._plan.schema import empty_plan
from amussis.app.commands.resolve.plan_load import (
    DegradedPlanWarningState,
    ResolvePlanAccess,
)
from amussis.base.exception_sets import PlanGateBlockedError
from amussis.engine._state.schema import empty_state
from amussis.engine.contracts.issues import make_issue
from amussis.engine.state_api import save_state

_NOTE = "Refactored the module to use proper dependency injection patterns"
_ATTEST = "I have actually fixed this and I am not gaming the score."


def _access(plan: dict | None, *, degraded: bool = False) -> ResolvePlanAccess:
    return ResolvePlanAccess(
        plan=plan,
        degraded=degraded,
        error_kind="RuntimeError" if degraded else None,
        warning_state=DegradedPlanWarningState(),
    )


def _issue(detector: str, path: str, name: str, summary: str) -> dict:
    return make_issue(
        detector,
        path,
        name,
        tier=2,
        confidence="high",
        summary=summary,
    )


def _resolve_args(pattern: str) -> argparse.Namespace:
    return argparse.Namespace(
        patterns=[pattern],
        status="fixed",
        verdict=None,
        verdict_reason=None,
        note=_NOTE,
        attest=_ATTEST,
        force_resolve=False,
        state=None,
        lang=None,
        path=".",
        exclude=None,
    )


def _degraded_protected_access(protected_id: str) -> ResolvePlanAccess:
    return _access(
        {
            "epic_triage_meta": {
                "protected_review_issue_ids": [protected_id],
            }
        },
        degraded=True,
    )


def _snapshot(root: Path) -> dict[str, bytes | None]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes() if path.is_file() else None
        for path in sorted(root.rglob("*"))
    }


def test_protected_target_guard_expands_cluster_from_locked_plan() -> None:
    held = _issue("review", "src/held.py", "held", "held review")
    other = _issue("smells", "src/other.py", "other", "other issue")
    state = empty_state()
    state["work_items"] = {held["id"]: held, other["id"]: other}
    state["plan"] = {
        "queue_order": [],
        "clusters": {"locked-cluster": {"issue_ids": [held["id"], other["id"]]}},
        "epic_triage_meta": {"protected_review_issue_ids": [held["id"]]},
    }
    pre_lock = _access({"queue_order": [], "clusters": {}})
    args = argparse.Namespace(patterns=["locked-cluster"], status="fixed", note="done")

    with pytest.raises(PlanGateBlockedError) as excinfo:
        _refuse_protected_targets(
            state,
            args,
            plan_access=pre_lock,
            protected_ids={held["id"]},
        )

    assert held["id"] in excinfo.value.message


def test_protected_target_guard_falls_back_when_state_has_no_plan() -> None:
    held = _issue("review", "src/held.py", "held", "held review")
    other = _issue("smells", "src/other.py", "other", "other issue")
    state = empty_state()
    del state["plan"]
    state["work_items"] = {held["id"]: held, other["id"]: other}
    pre_lock = _access(
        {
            "queue_order": [],
            "clusters": {"cluster": {"issue_ids": [held["id"], other["id"]]}},
        }
    )
    args = argparse.Namespace(patterns=["cluster"], status="fixed", note="done")

    with pytest.raises(PlanGateBlockedError) as excinfo:
        _refuse_protected_targets(
            state,
            args,
            plan_access=pre_lock,
            protected_ids={held["id"]},
        )

    assert held["id"] in excinfo.value.message


def test_protected_target_guard_ignores_member_removed_from_locked_cluster() -> None:
    held = _issue("review", "src/held.py", "held", "held review")
    other = _issue("smells", "src/other.py", "other", "other issue")
    state = empty_state()
    state["work_items"] = {held["id"]: held, other["id"]: other}
    state["plan"] = {
        "queue_order": [],
        "clusters": {"cluster": {"issue_ids": [other["id"]]}},
    }
    pre_lock = _access(
        {
            "queue_order": [],
            "clusters": {"cluster": {"issue_ids": [held["id"], other["id"]]}},
        }
    )
    args = argparse.Namespace(patterns=["cluster"], status="fixed", note="done")

    assert (
        _refuse_protected_targets(
            state,
            args,
            plan_access=pre_lock,
            protected_ids={held["id"]},
        )
        is None
    )


def test_resolve_all_patterns_expands_cluster_from_locked_state_plan() -> None:
    removed = _issue("unused", "src/removed.py", "gone", "removed member")
    kept = _issue("unused", "src/kept.py", "stay", "kept member")
    state = empty_state()
    state["work_items"] = {removed["id"]: removed, kept["id"]: kept}
    state["plan"] = {
        "queue_order": [],
        "clusters": {"cluster": {"issue_ids": [kept["id"]]}},
    }
    pre_lock = _access(
        {
            "queue_order": [],
            "clusters": {"cluster": {"issue_ids": [removed["id"], kept["id"]]}},
        }
    )
    args = argparse.Namespace(patterns=["cluster"], status="fixed", note="done")

    resolved = _resolve_all_patterns(
        state,
        args,
        attestation="attested",
        plan_access=pre_lock,
    )

    assert resolved == [kept["id"]]
    assert state["work_items"][kept["id"]]["status"] == "fixed"
    assert state["work_items"][removed["id"]]["status"] == "open"


def test_queue_order_guard_reads_locked_state_plan(monkeypatch) -> None:
    first = _issue("unused", "src/first.py", "first", "first")
    second = _issue("unused", "src/second.py", "second", "second")
    state = empty_state()
    state["work_items"] = {first["id"]: first, second["id"]: second}
    locked_plan = empty_plan()
    locked_plan["queue_order"] = [first["id"], second["id"]]
    state["plan"] = locked_plan
    stale_plan = empty_plan()
    stale_plan["queue_order"] = [second["id"], first["id"]]
    pre_lock = _access(stale_plan)
    args = argparse.Namespace(
        patterns=[second["id"]],
        status="fixed",
        note="done",
        force_resolve=False,
        attest="",
    )
    monkeypatch.setattr(
        resolve_cmd_mod, "require_triage_current_or_exit", lambda **_kwargs: None
    )

    with pytest.raises(PlanGateBlockedError) as excinfo:
        _run_guards(state, args, plan_access=pre_lock, protected_ids=set())

    assert "Queue order guard refused" in excinfo.value.message


def test_resolve_all_patterns_keeps_degraded_fallback_without_embedded_plan(
    capsys,
) -> None:
    state = empty_state()
    del state["plan"]
    issue = _issue("unused", "src/a.py", "a", "open issue")
    state["work_items"] = {issue["id"]: issue}
    degraded = _access(None, degraded=True)
    args = argparse.Namespace(patterns=["cluster-a"], status="fixed", note="done")

    resolved = _resolve_all_patterns(
        state,
        args,
        attestation="attested",
        plan_access=degraded,
    )

    assert resolved == []
    assert state["work_items"][issue["id"]]["status"] == "open"
    err = capsys.readouterr().err
    assert "Warning: resolve is running in degraded mode" in err
    assert "Cluster-name pattern expansion is disabled" in err


def test_preflight_real_resolve_unions_degraded_fallback_protected_hold(
    monkeypatch, tmp_path, capsys
) -> None:
    held = _issue("review", "src/held.py", "held", "held review")
    state = empty_state()
    state["work_items"] = {held["id"]: held}
    state["issues"] = state["work_items"]
    state["plan"] = empty_plan()
    state_file = tmp_path / ".amussis" / "state.json"
    monkeypatch.setattr(resolve_cmd_mod, "state_path", lambda _args: state_file)
    monkeypatch.setattr(
        resolve_cmd_mod,
        "load_resolve_plan_access",
        lambda: _degraded_protected_access(held["id"]),
    )
    before = copy.deepcopy(state)

    with pytest.raises(PlanGateBlockedError) as excinfo:
        preflight_real_resolve(state, _resolve_args(held["id"]))

    assert held["id"] in excinfo.value.message
    assert state == before
    assert state["work_items"][held["id"]]["status"] == "open"
    assert not state_file.parent.exists()
    assert "Resolved:" not in capsys.readouterr().out


def test_cmd_resolve_atomic_unions_degraded_fallback_protected_hold(
    monkeypatch, tmp_path, capsys
) -> None:
    held = _issue("review", "src/held.py", "held", "held review")
    state = empty_state()
    state["work_items"] = {held["id"]: held}
    state["issues"] = state["work_items"]
    state["plan"] = empty_plan()
    state_file = tmp_path / ".amussis" / "state.json"
    save_state(state, state_file)
    before = _snapshot(tmp_path)
    assert state_file.exists()
    monkeypatch.setattr(resolve_cmd_mod, "state_path", lambda _args: state_file)
    monkeypatch.setattr(
        resolve_cmd_mod,
        "load_resolve_plan_access",
        lambda: _degraded_protected_access(held["id"]),
    )
    preflight_calls: list[tuple[dict, dict]] = []
    after_commit_calls: list[bool] = []

    def before_real(simulated_state: dict, simulated_plan: dict):
        preflight_calls.append((simulated_state, simulated_plan))

        def after_commit() -> None:
            after_commit_calls.append(True)

        return after_commit

    with pytest.raises(PlanGateBlockedError) as excinfo:
        cmd_resolve_atomic(
            _resolve_args(held["id"]), before_real=before_real
        )

    assert held["id"] in excinfo.value.message
    assert len(preflight_calls) == 1
    assert after_commit_calls == []
    assert _snapshot(tmp_path) == before
    assert not state_file.with_suffix(".json.bak").exists()
    assert not state_file.with_suffix(".json.lock").exists()
    assert not (state_file.parent / "progression.jsonl").exists()
    assert "Resolved:" not in capsys.readouterr().out
