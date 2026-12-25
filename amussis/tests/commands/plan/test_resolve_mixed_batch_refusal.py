"""Mixed-batch ``plan resolve`` must validate the real half before mutating.

A batch that mixes synthetic ids (``workflow::``,
``subjective::``, ``triage::``, ``strategy::``) with real issue patterns used
to finalize the synthetic half first — purge, progression log, ``plan.json``
save and a ``Resolved:`` line — and only then run the real half's cluster /
protected / zero-match refusals. A refusal therefore exited non-zero with
``plan.json`` already mutated and a success line on stdout, contradicting every
refusal message that claims "nothing was resolved".

These pins drive the real command handler against real files. Each refusal
test fails at ``2ae723bb06`` (plan.json mutated + ``Resolved:`` on stdout) and
passes once the real half is preflighted inside the plan lock, against the
pre-purge document.
"""

from __future__ import annotations

import argparse
import copy
from pathlib import Path

import pytest

from amussis import state as state_mod
from amussis.app.commands.helpers.command_runtime import CommandRuntime
from amussis.app.commands.plan.override import resolve_cmd as resolve_cmd_mod
from amussis.app.commands.plan.override.resolve_cmd import cmd_plan_resolve
from amussis.base.exception_sets import PlanGateBlockedError, UsageError
from amussis.engine._state.progression import progression_path
from amussis.engine.plan_state import empty_plan, load_plan, save_plan

_ATTEST = "I have actually reviewed this and I am not gaming the score."
_NOTE = "Verified the requested item against its recorded evidence."
_SYNTHETIC = "workflow::run-scan"
_RESOLVABLE_SYNTHETIC = "workflow::communicate-score"


def _seed_project(
    root: Path,
    *,
    protected: bool = False,
    empty_cluster: bool = False,
    fixed_real: bool = False,
    suppressed_cluster: bool = False,
    synthetic_id: str = _SYNTHETIC,
) -> tuple[Path, Path, str]:
    state_file = root / ".amussis" / "state.json"
    plan_file = state_file
    state = state_mod.empty_state()
    state["scan_count"] = 3
    state["last_scan"] = "2026-03-01T00:00:00+00:00"
    issue = state_mod.make_issue(
        "unused_import",
        "src/example.py",
        "alpha",
        tier=1,
        confidence="high",
        summary="alpha",
    )
    real_id = issue["id"]
    if fixed_real:
        issue["status"] = "fixed"
    state["work_items"][real_id] = issue

    plan = empty_plan()
    plan["queue_order"] = [synthetic_id, real_id]
    if protected:
        plan["epic_triage_meta"] = {"protected_review_issue_ids": [real_id]}
    if empty_cluster:
        plan["clusters"] = {"empty-cluster": {"issue_ids": []}}
    if suppressed_cluster:
        issue["suppressed"] = True
        plan["clusters"] = {"suppressed-cluster": {"issue_ids": [real_id]}}

    state_mod.save_state(state, state_file)
    save_plan(plan, plan_file, rotate_backup=False)
    return state_file, plan_file, real_id


def _args(
    state_file: Path, root: Path, patterns: list[str], state: dict
) -> argparse.Namespace:
    runtime = CommandRuntime(
        config={}, state=copy.deepcopy(state), state_path=state_file
    )
    return argparse.Namespace(
        patterns=patterns,
        attest=_ATTEST,
        note=_NOTE,
        confirm=False,
        force_resolve=False,
        state=str(state_file),
        lang="python",
        path=str(root),
        exclude=None,
        runtime=runtime,
    )


def _assert_plan_untouched(plan_file: Path, before: bytes) -> None:
    assert plan_file.read_bytes() == before
    assert not plan_file.with_suffix(".json.bak").exists()
    assert not progression_path().exists()


def test_mixed_batch_cluster_refusal_leaves_plan_byte_identical(
    set_project_root, monkeypatch, capsys
) -> None:
    root = set_project_root
    monkeypatch.chdir(root)
    state_file, plan_file, _ = _seed_project(root, empty_cluster=True)
    state = state_mod.load_state(state_file)
    before = plan_file.read_bytes()

    with pytest.raises(PlanGateBlockedError) as excinfo:
        cmd_plan_resolve(
            _args(state_file, root, [_SYNTHETIC, "empty-cluster"], state)
        )

    assert excinfo.value.exit_code == 3
    _assert_plan_untouched(plan_file, before)
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Resolved:" not in captured.out
    assert "empty-cluster" in captured.err


def test_mixed_batch_protected_refusal_leaves_plan_byte_identical(
    set_project_root, monkeypatch, capsys
) -> None:
    root = set_project_root
    monkeypatch.chdir(root)
    state_file, plan_file, real_id = _seed_project(root, protected=True)
    state = state_mod.load_state(state_file)
    before = plan_file.read_bytes()

    with pytest.raises(PlanGateBlockedError) as excinfo:
        cmd_plan_resolve(_args(state_file, root, [_SYNTHETIC, real_id], state))

    assert excinfo.value.exit_code == 3
    assert real_id in excinfo.value.message
    _assert_plan_untouched(plan_file, before)
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Resolved:" not in captured.out


def test_mixed_batch_zero_match_refusal_leaves_plan_byte_identical(
    set_project_root, monkeypatch, capsys
) -> None:
    root = set_project_root
    monkeypatch.chdir(root)
    state_file, plan_file, _ = _seed_project(root)
    state = state_mod.load_state(state_file)
    before = plan_file.read_bytes()

    with pytest.raises(UsageError) as excinfo:
        cmd_plan_resolve(
            _args(state_file, root, [_SYNTHETIC, "typo::nope"], state)
        )

    assert excinfo.value.exit_code == 2
    assert excinfo.value.message == "No open issues matching: typo::nope"
    _assert_plan_untouched(plan_file, before)
    plan_after = load_plan(plan_file)
    assert _SYNTHETIC in plan_after["queue_order"]
    assert plan_after["execution_log"] == []
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Resolved:" not in captured.out


def test_mixed_batch_already_fixed_real_refusal_leaves_plan_byte_identical(
    set_project_root, monkeypatch, capsys
) -> None:
    """A real pattern whose only match is already ``fixed`` resolves nothing.

    ``cmd_resolve`` refuses it as a zero-match (``_resolve_matches`` skips
    non-open ids), so the mixed batch must refuse before the synthetic purge.
    """
    root = set_project_root
    monkeypatch.chdir(root)
    state_file, plan_file, real_id = _seed_project(root, fixed_real=True)
    state = state_mod.load_state(state_file)
    before = plan_file.read_bytes()

    with pytest.raises(UsageError) as excinfo:
        cmd_plan_resolve(_args(state_file, root, [_SYNTHETIC, real_id], state))

    assert excinfo.value.exit_code == 2
    assert excinfo.value.message == f"No open issues matching: {real_id}"
    _assert_plan_untouched(plan_file, before)
    assert capsys.readouterr().out == ""


def test_mixed_batch_suppressed_cluster_refusal_leaves_plan_byte_identical(
    set_project_root, monkeypatch, capsys
) -> None:
    """A cluster whose only member is open-but-suppressed resolves nothing.

    ``check_cluster_guard`` counts the member by status alone, so the guard
    passes; ``_resolve_matches`` then skips it as suppressed. The mixed batch
    must still refuse before the synthetic purge.
    """
    root = set_project_root
    monkeypatch.chdir(root)
    state_file, plan_file, _ = _seed_project(root, suppressed_cluster=True)
    state = state_mod.load_state(state_file)
    before = plan_file.read_bytes()

    with pytest.raises(UsageError) as excinfo:
        cmd_plan_resolve(
            _args(state_file, root, [_SYNTHETIC, "suppressed-cluster"], state)
        )

    assert excinfo.value.exit_code == 2
    assert excinfo.value.message == "No open issues matching: suppressed-cluster"
    _assert_plan_untouched(plan_file, before)
    assert capsys.readouterr().out == ""


def test_mixed_zero_match_matches_all_real_zero_match(
    set_project_root, monkeypatch
) -> None:
    root = set_project_root
    monkeypatch.chdir(root)
    state_file, plan_file, _ = _seed_project(root)
    state = state_mod.load_state(state_file)
    before = plan_file.read_bytes()

    with pytest.raises(UsageError) as all_real:
        cmd_plan_resolve(_args(state_file, root, ["typo::nope"], state))
    with pytest.raises(UsageError) as mixed:
        cmd_plan_resolve(
            _args(state_file, root, [_SYNTHETIC, "typo::nope"], state)
        )

    assert all_real.value.exit_code == mixed.value.exit_code == 2
    assert all_real.value.message == mixed.value.message
    assert plan_file.read_bytes() == before


def test_valid_mixed_batch_still_resolves_both_halves(
    set_project_root, monkeypatch, capsys
) -> None:
    root = set_project_root
    monkeypatch.chdir(root)
    state_file, plan_file, real_id = _seed_project(
        root, synthetic_id=_RESOLVABLE_SYNTHETIC
    )
    state = state_mod.load_state(state_file)

    cmd_plan_resolve(_args(state_file, root, [_RESOLVABLE_SYNTHETIC, real_id], state))

    out = capsys.readouterr().out
    assert f"Resolved: {_RESOLVABLE_SYNTHETIC}" in out
    assert "Resolved 1 issue(s) as fixed:" in out
    assert state_mod.load_state(state_file)["work_items"][real_id]["status"] == "fixed"
    plan = load_plan(plan_file)
    assert plan["queue_order"] == []
    assert any(
        entry.get("action") == "done"
        and _RESOLVABLE_SYNTHETIC in entry.get("issue_ids", [])
        for entry in plan["execution_log"]
    )


@pytest.mark.parametrize("include_real", [False, True])
def test_plan_backed_run_scan_refuses_without_scan(
    set_project_root, monkeypatch, capsys, include_real
) -> None:
    """An active run-scan row is an action, never a false completion."""
    root = set_project_root
    monkeypatch.chdir(root)
    state_file, plan_file, real_id = _seed_project(root)
    state = state_mod.load_state(state_file)
    before = plan_file.read_bytes()
    patterns = [_SYNTHETIC]
    if include_real:
        patterns.append(real_id)

    with pytest.raises(PlanGateBlockedError) as excinfo:
        cmd_plan_resolve(_args(state_file, root, patterns, state))

    assert excinfo.value.exit_code == 3
    assert "amussis scan" in excinfo.value.message
    _assert_plan_untouched(plan_file, before)
    assert state_mod.load_state(state_file)["work_items"][real_id]["status"] == "open"
    assert "Resolved:" not in capsys.readouterr().out


@pytest.mark.parametrize("include_real", [False, True])
def test_glob_batch_refuses_active_run_scan_outside_queue_order(
    set_project_root, monkeypatch, capsys, include_real
) -> None:
    """A glob must catch an active run-scan row absent from queue_order."""
    root = set_project_root
    monkeypatch.chdir(root)
    state_file, plan_file, real_id = _seed_project(
        root, synthetic_id=_RESOLVABLE_SYNTHETIC
    )
    state = state_mod.load_state(state_file)
    before = plan_file.read_bytes()
    patterns = ["workflow::*"]
    if include_real:
        patterns.append(real_id)

    with pytest.raises(PlanGateBlockedError) as excinfo:
        cmd_plan_resolve(_args(state_file, root, patterns, state))

    assert excinfo.value.exit_code == 3
    assert "amussis scan" in excinfo.value.message
    _assert_plan_untouched(plan_file, before)
    assert "Resolved:" not in capsys.readouterr().out


def test_synthetic_only_batch_is_unchanged_and_loads_no_runtime(
    set_project_root, monkeypatch, capsys
) -> None:
    root = set_project_root
    monkeypatch.chdir(root)
    state_file, plan_file, real_id = _seed_project(
        root, synthetic_id=_RESOLVABLE_SYNTHETIC
    )

    def _boom(_args: argparse.Namespace) -> None:
        raise AssertionError(
            "a synthetic-only batch must not load the command runtime"
        )

    monkeypatch.setattr(resolve_cmd_mod, "command_runtime", _boom)
    args = argparse.Namespace(
        patterns=[_RESOLVABLE_SYNTHETIC],
        attest=None,
        note=None,
        confirm=False,
        force_resolve=False,
        state=str(state_file),
        lang="python",
        path=str(root),
        exclude=None,
    )
    cmd_plan_resolve(args)

    assert f"Resolved: {_RESOLVABLE_SYNTHETIC}" in capsys.readouterr().out
    assert state_mod.load_state(state_file)["work_items"][real_id]["status"] == "open"
    assert load_plan(plan_file)["queue_order"] == [real_id]


def test_valid_mixed_batch_keeps_the_pre_invocation_backup(
    set_project_root, monkeypatch, capsys
) -> None:
    """The real half saves again after the workflow; ``.bak`` must not move.

    ``plan resolve`` writes ``plan.json`` twice in a mixed batch: the workflow
    transaction save for the synthetic half, then the living-plan save for the
    real half. The second write used to rotate too, leaving ``.bak`` with the
    post-workflow intermediate (synthetic purged, real item still queued)
    instead of the document the invocation started from.
    """
    root = set_project_root
    monkeypatch.chdir(root)
    state_file, plan_file, real_id = _seed_project(
        root, synthetic_id=_RESOLVABLE_SYNTHETIC
    )
    state = state_mod.load_state(state_file)
    before = plan_file.read_bytes()

    cmd_plan_resolve(_args(state_file, root, [_RESOLVABLE_SYNTHETIC, real_id], state))
    capsys.readouterr()

    assert plan_file.with_suffix(".json.bak").read_bytes() == before
