"""Deferred recovery keeps a locked resolve refusal from touching a recoverable layout.

``cmd_resolve`` and ``cmd_resolve_atomic`` run a read-only preview before the
state lock. A guard can still change between that outer preflight and the
locked revalidation. The write door must defer real recovery until the mutator
accepts, so a locked refusal leaves a corrupt-primary backup or legacy sibling
layout byte-identical (apart from the pre-existing lock sidecar).
"""

from __future__ import annotations

import argparse
from pathlib import Path

import pytest

import amussis.app.commands.resolve.cmd as resolve_mod
from amussis.app.commands.resolve.plan_load import (
    DegradedPlanWarningState,
    ResolvePlanAccess,
)
from amussis.base.exception_sets import PlanGateBlockedError
from amussis.engine._plan.schema import empty_plan
from amussis.engine._state.schema import empty_state
from amussis.engine.contracts.issues import make_issue
from amussis.engine.state_api import save_state
from amussis.engine.plan_state import save_plan

_NOTE = "Refactored the module to use proper dependency injection patterns"
_ATTEST = "I have actually fixed this and I am not gaming the score."


def _issue(path: str, name: str) -> dict:
    return make_issue(
        "unused",
        path,
        name,
        tier=1,
        confidence="high",
        summary="sample finding",
    )


def _resolve_args(issue_id: str) -> argparse.Namespace:
    return argparse.Namespace(
        patterns=[issue_id],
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


def _access(plan: dict) -> ResolvePlanAccess:
    return ResolvePlanAccess(
        plan=plan,
        degraded=False,
        error_kind=None,
        warning_state=DegradedPlanWarningState(),
    )


def _snapshot(root: Path) -> dict[str, bytes | None]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes() if path.is_file() else None
        for path in sorted(root.rglob("*"))
    }


def _seed_corrupt_backup(tmp_path: Path) -> tuple[Path, Path, bytes, str, dict]:
    issue = _issue("src/sample.py", "sample")
    state = empty_state()
    state["work_items"] = {issue["id"]: issue}
    state["issues"] = state["work_items"]
    plan = empty_plan()
    plan["queue_order"] = [issue["id"]]
    state["plan"] = plan
    state_file = tmp_path / ".amussis" / "state.json"
    state_file.parent.mkdir(parents=True)
    save_state(state, state_file)
    save_plan(plan, state_file, rotate_backup=False)
    backup = state_file.with_name("state.json.bak")
    backup.write_bytes(state_file.read_bytes())
    corrupt = b'{"version": 7, "broken": '
    state_file.write_bytes(corrupt)
    return state_file, backup, corrupt, issue["id"], plan


def _seed_legacy_sibling(tmp_path: Path) -> tuple[Path, Path, str, dict]:
    issue = _issue("src/sample.py", "sample")
    sibling_issue = _issue("src/sample.py", "sibling")
    state = empty_state()
    state["work_items"] = {issue["id"]: issue}
    state["issues"] = state["work_items"]
    plan = empty_plan()
    plan["queue_order"] = [issue["id"]]
    state["plan"] = plan
    state_file = tmp_path / ".amussis" / "state.json"
    state_file.parent.mkdir(parents=True)
    save_state(state, state_file)
    save_plan(plan, state_file, rotate_backup=False)
    sibling = state_file.with_name("state-python.json")
    sibling_state = empty_state()
    sibling_state["work_items"] = {sibling_issue["id"]: sibling_issue}
    sibling_state["issues"] = sibling_state["work_items"]
    sibling_state["plan"] = empty_plan()
    save_state(sibling_state, sibling, rotate_backup=False)
    return state_file, sibling, issue["id"], plan


@pytest.mark.parametrize("layout", ["corrupt-backup", "legacy-sibling"])
@pytest.mark.parametrize("mode", ["real", "atomic"])
def test_locked_guard_change_leaves_recoverable_layout_untouched(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    layout: str,
    mode: str,
) -> None:
    if layout == "corrupt-backup":
        state_file, backup, corrupt, issue_id, plan = _seed_corrupt_backup(tmp_path)
        backup_before = backup.read_bytes()
    else:
        state_file, sibling, issue_id, plan = _seed_legacy_sibling(tmp_path)
        sibling_before = sibling.read_bytes()

    lock_path = state_file.with_suffix(".json.lock")
    lock_path.unlink(missing_ok=True)
    # The lock sidecar is the one pre-existing artifact allowed here: the lock
    # protocol may create it, but must not unlink or rewrite it on refusal.
    lock_path.write_bytes(b"pre-existing-lock-sidecar")
    before = _snapshot(tmp_path)

    monkeypatch.setattr(resolve_mod, "state_path", lambda _args: state_file)
    monkeypatch.setattr(resolve_mod, "load_resolve_plan_access", lambda: _access(plan))
    guard_calls: list[str] = []

    def changing_triage_guard(**_kwargs):
        guard_calls.append("triage")
        if len(guard_calls) == 2:
            raise PlanGateBlockedError(
                "locked guard changed between preflight and revalidation"
            )

    monkeypatch.setattr(
        resolve_mod, "require_triage_current_or_exit", changing_triage_guard
    )
    monkeypatch.setattr(
        resolve_mod, "_check_queue_order_guard", lambda *_args, **_kwargs: False
    )
    monkeypatch.setattr(
        resolve_mod,
        "update_living_plan_after_resolve",
        lambda **_kwargs: pytest.fail("resolve completion ran after refusal"),
    )
    monkeypatch.setattr(
        resolve_mod,
        "emit_living_plan_after_commit",
        lambda *_args, **_kwargs: pytest.fail("completion ran after refusal"),
    )
    monkeypatch.setattr(
        resolve_mod,
        "_emit_after_commit",
        lambda *_args, **_kwargs: pytest.fail("completion ran after refusal"),
    )

    after_commit_calls: list[bool] = []

    def before_real(_state: dict, _plan: dict):
        def after_commit() -> None:
            after_commit_calls.append(True)

        return after_commit

    args = _resolve_args(issue_id)
    with pytest.raises(PlanGateBlockedError, match="locked guard changed"):
        if mode == "real":
            resolve_mod.cmd_resolve(args)
        else:
            resolve_mod.cmd_resolve_atomic(args, before_real=before_real)

    assert guard_calls == ["triage", "triage"]
    assert after_commit_calls == []
    assert _snapshot(tmp_path) == before
    assert not list(state_file.parent.glob("state.json.corrupted*"))
    assert not state_file.parent.joinpath("progression.jsonl").exists()
    if layout == "corrupt-backup":
        assert state_file.read_bytes() == corrupt
        assert backup.read_bytes() == backup_before
    else:
        assert sibling.read_bytes() == sibling_before
        assert not sibling.with_name("state-python.json.bak").exists()
    assert "Resolved" not in capsys.readouterr().out
