"""The run-scan refusal follows ``postflight_scan_pending``, not stale rows."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import pytest

import amussis.app.commands.plan.override.resolve_workflow as resolve_workflow_mod
import amussis.app.commands.plan.override.resolve_workflow_guard as resolve_workflow_guard_mod
from amussis import state as state_mod
from amussis.app.commands.plan.override.resolve_workflow_guard import (
    refuse_active_run_scan,
)
from amussis.engine.state_api import state_file_lock, state_lock_held
from amussis.base.exception_sets import (
    ForwardIncompatibleWriteRefused,
    PlanGateBlockedError,
)
from amussis.engine.plan_state import (
    WORKFLOW_RUN_SCAN_ID,
    WORKFLOW_SCORE_CHECKPOINT_ID,
    empty_plan,
    save_plan,
)
from amussis.tests.commands.plan._plan_workflow_helpers import (
    patch_workflow_pending_refusal,
    run_resolved_workflow_case,
    workflow_resolve_args,
)

_RUN_SCAN = WORKFLOW_RUN_SCAN_ID


def test_active_run_scan_refuses_even_when_not_in_queue_order() -> None:
    plan = {"queue_order": [], "refresh_state": {}}

    with pytest.raises(PlanGateBlockedError) as excinfo:
        refuse_active_run_scan(plan, [_RUN_SCAN])

    assert "amussis scan" in excinfo.value.message


def test_completed_run_scan_row_left_in_queue_order_is_not_active() -> None:
    plan = {
        "queue_order": [_RUN_SCAN],
        "refresh_state": {"postflight_scan_completed_at_scan_count": 2},
    }

    assert refuse_active_run_scan(plan, [_RUN_SCAN]) is None


@pytest.mark.parametrize("synthetic_ids", [[_RUN_SCAN], ["workflow::*"]])
def test_pending_run_scan_not_in_queue_refuses_before_pattern_expansion(
    monkeypatch,
    synthetic_ids,
) -> None:
    plan = {"queue_order": [], "clusters": {}, "refresh_state": {}}
    calls: list[str] = []

    patch_workflow_pending_refusal(monkeypatch, plan, calls)
    args = argparse.Namespace(
        force_resolve=False, state=None, lang=None, path=".", exclude=None
    )

    with pytest.raises(PlanGateBlockedError) as excinfo:
        resolve_workflow_mod.resolve_workflow_patterns(
            args,
            synthetic_ids=synthetic_ids,
            real_patterns=[],
            note=None,
        )

    assert "amussis scan" in excinfo.value.message
    assert calls == []


def test_stale_completed_run_scan_resolves_instead_of_refusing(
    monkeypatch, capsys
) -> None:
    plan = {
        "queue_order": [_RUN_SCAN],
        "clusters": {},
        "refresh_state": {"postflight_scan_completed_at_scan_count": 2},
    }
    outcome, calls = run_resolved_workflow_case(
        monkeypatch, plan, issue_id=_RUN_SCAN, capsys=capsys
    )
    assert outcome.status == "handled"
    assert ("purge", [_RUN_SCAN]) in calls


def _root_snapshot(root: Path) -> dict[str, tuple[str, bytes | str | None]]:
    entries: dict[str, tuple[str, bytes | str | None]] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            entries[relative] = ("link", os.readlink(path))
        elif path.is_dir():
            entries[relative] = ("dir", None)
        else:
            entries[relative] = ("file", path.read_bytes())
    return entries


def test_under_lock_refusal_keeps_shared_lock_and_leaves_plan_untouched(
    set_project_root, monkeypatch, capsys
) -> None:
    """A refusal first detected under the lock only adds the lock sidecar."""
    root = set_project_root
    monkeypatch.chdir(root)
    state_file = root / ".amussis" / "state.json"
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_mod.save_state(state_mod.empty_state(), state_file)
    initial_plan = empty_plan()
    initial_plan["queue_order"] = [WORKFLOW_SCORE_CHECKPOINT_ID]
    initial_plan["epic_triage_meta"] = {
        "triage_stages": {},
        "last_completed_at": "2026-03-09T00:00:00+00:00",
    }
    initial_plan["scan_count_at_plan_start"] = 5
    save_plan(initial_plan, state_file, rotate_backup=False)
    lock_path = state_file.with_suffix(".json.lock")
    lock_path.unlink(missing_ok=True)
    before = state_file.read_bytes()
    changed_plan = dict(initial_plan)
    changed_plan["epic_triage_meta"] = {"triage_stages": {}}
    loads = iter([initial_plan, changed_plan])

    monkeypatch.setattr(
        resolve_workflow_mod, "load_plan", lambda **_kwargs: next(loads)
    )
    monkeypatch.setattr(
        resolve_workflow_guard_mod,
        "load_state_preview",
        lambda _path: {"scan_count": 6},
    )
    snapshot_before = _root_snapshot(root)

    outcome = resolve_workflow_mod.resolve_workflow_patterns(
        workflow_resolve_args(state=state_file),
        synthetic_ids=[WORKFLOW_SCORE_CHECKPOINT_ID],
        real_patterns=[],
        note=None,
    )

    assert outcome.status == "blocked"
    assert "Resolved:" not in capsys.readouterr().out
    snapshot_after = _root_snapshot(root)
    lock_relative = lock_path.relative_to(root).as_posix()
    assert set(snapshot_after) - set(snapshot_before) == {lock_relative}
    for relative, entry in snapshot_before.items():
        assert snapshot_after[relative] == entry
    assert state_file.read_bytes() == before
    assert lock_path.exists()
    assert not state_file.with_suffix(".json.bak").exists()
    assert not state_file.with_name("state.json.corrupted").exists()
    lock_inode = lock_path.stat().st_ino
    with state_file_lock(lock_path, timeout=0.2):
        assert state_lock_held(lock_path)
        assert lock_path.stat().st_ino == lock_inode
    assert not state_lock_held(lock_path)
    assert lock_path.stat().st_ino == lock_inode


@pytest.mark.parametrize(
    "marker_source",
    ["plan", "preview"],
)
def test_synthetic_only_preflight_refuses_forward_incompatible_before_lock(
    set_project_root, monkeypatch, marker_source
) -> None:
    root = set_project_root
    monkeypatch.chdir(root)
    plan = {
        "queue_order": [WORKFLOW_SCORE_CHECKPOINT_ID],
        "clusters": {},
        "epic_triage_meta": {
            "triage_stages": {},
            "last_completed_at": "2026-03-09T00:00:00+00:00",
        },
        "scan_count_at_plan_start": 5,
    }
    preview: dict = {"scan_count": 6}
    if marker_source == "plan":
        plan["_forward_incompatible"] = 99
    else:
        preview["_forward_incompatible"] = True
        preview["version"] = 7
    monkeypatch.setattr(
        resolve_workflow_mod, "load_plan", lambda **_kwargs: plan
    )
    monkeypatch.setattr(
        resolve_workflow_guard_mod, "load_state_preview", lambda _path: preview
    )

    with pytest.raises(ForwardIncompatibleWriteRefused) as excinfo:
        resolve_workflow_mod.resolve_workflow_patterns(
            workflow_resolve_args(state=root / ".amussis" / "state.json"),
            synthetic_ids=[WORKFLOW_SCORE_CHECKPOINT_ID],
            real_patterns=[],
            note=None,
        )

    assert excinfo.value.code == "forward-incompatible-write"
    assert excinfo.value.exit_code == 3
    assert "newer amussis version" in excinfo.value.message
    assert not list(root.rglob("*.lock"))
    assert not list(root.rglob("*.bak"))
