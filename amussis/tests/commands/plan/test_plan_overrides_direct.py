"""Direct tests for plan override helper modules."""

from __future__ import annotations

import argparse
import copy
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.app.commands.plan.override.io as override_io_mod
import amussis.app.commands.plan.override.plan_verbs as override_misc_mod
import amussis.app.commands.plan.override.resolve_cmd as override_resolve_cmd_mod
import amussis.app.commands.plan.override.resolve_helpers as resolve_helpers_mod
import amussis.app.commands.plan.override.resolve_workflow as resolve_workflow_mod
import amussis.engine._plan.operations.workflow_resolution as workflow_resolution_mod
from amussis.engine.plan_ops import blocked_triage_stages, split_synthetic_patterns
from amussis.engine.plan_state import WORKFLOW_SCORE_CHECKPOINT_ID
import amussis.app.commands.plan.override.skip as override_skip_mod
import amussis.app.commands.plan.reorder_handlers as reorder_handlers_mod
import amussis.state as state_mod
from amussis.engine.plan_state import save_plan
from amussis.base.exception_sets import (
    EXIT_USAGE,
    CommandError,
    PlanGateBlockedError,
    UsageError,
)


@pytest.fixture(autouse=True)
def _engine_log_uses_app_binding(monkeypatch):
    """Engine policy logs through the app binding these tests monkeypatch."""
    monkeypatch.setattr(
        workflow_resolution_mod,
        "append_log_entry",
        lambda *_a, **_k: resolve_workflow_mod.append_log_entry(*_a, **_k),
    )



def test_override_io_snapshot_restore_and_plan_file_resolution(
    monkeypatch, tmp_path
) -> None:
    assert override_io_mod._plan_file_for_state(None) is None

    state_path = tmp_path / "state.json"
    expected_plan_path = tmp_path / "state.plan.json"
    monkeypatch.setattr(
        override_io_mod, "plan_path_for_state", lambda _path: expected_plan_path
    )
    assert override_io_mod._plan_file_for_state(state_path) == expected_plan_path

    seen: dict[str, object] = {}

    def _door(fn, state_path_arg, *, plan_path=None, **_kwargs):
        seen["state"] = state_path_arg
        seen["plan"] = plan_path
        return fn({"state": True}, {"plan": True})

    monkeypatch.setattr(override_io_mod, "mutate_state_and_plan", _door)
    result = override_io_mod.plan_state_transaction(
        lambda state, plan: (state["state"], plan["plan"]),
        state_path=state_path,
    )

    assert result == (True, True)
    assert seen == {"state": state_path, "plan": expected_plan_path}


def test_override_resolve_helpers_cover_synthetic_split_and_blocked_stages(
    capsys,
) -> None:
    synthetic, remaining = split_synthetic_patterns(
        [
            "triage::reflect",
            "workflow::communicate-score",
            "strategy::owner-boundary-type-safety",
            "unused::src/a.py::X",
        ]
    )
    assert synthetic == [
        "triage::reflect",
        "workflow::communicate-score",
        "strategy::owner-boundary-type-safety",
    ]
    assert remaining == ["unused::src/a.py::X"]

    plan = {
        "queue_order": ["triage::observe", "triage::reflect", "triage::organize"],
        "epic_triage_meta": {"triage_stages": {}},
    }
    blocked = blocked_triage_stages(plan)
    assert blocked["triage::reflect"] == ["triage::observe"]
    assert blocked["triage::organize"] == ["triage::reflect"]

    state = {
        "issues": {
            "i1": {"status": "open", "summary": "First", "detector": "review"},
            "i2": {"status": "open", "summary": "Second", "detector": "review"},
        }
    }
    cluster_plan = {"clusters": {"small": {"issue_ids": ["i1", "i2"]}}}
    blocked_cluster = resolve_helpers_mod.check_cluster_guard(
        ["small"], cluster_plan, state
    )
    assert blocked_cluster is False
    out = capsys.readouterr().out
    assert out == ""

    step_cluster_plan = {
        "clusters": {
            "step-cluster": {
                "issue_ids": ["i1", "i2"],
                "action_steps": [{"title": "Do auth fix", "issue_refs": ["i1", "i2"]}],
            }
        }
    }
    blocked_step_cluster = resolve_helpers_mod.check_cluster_guard(
        ["step-cluster"], step_cluster_plan, state
    )
    assert blocked_step_cluster is False


def test_override_resolve_cmd_confirm_allows_small_cluster(monkeypatch) -> None:
    state = {
        "issues": {
            "i1": {"status": "open", "summary": "First", "detector": "review"},
            "i2": {"status": "open", "summary": "Second", "detector": "review"},
        }
    }
    plan = {"clusters": {"small": {"issue_ids": ["i1", "i2"]}}}
    delegated: list[argparse.Namespace] = []

    monkeypatch.setattr(
        override_resolve_cmd_mod,
        "command_runtime",
        lambda _args: SimpleNamespace(state=state),
    )
    monkeypatch.setattr(override_resolve_cmd_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(override_resolve_cmd_mod, "cmd_resolve", delegated.append)

    override_resolve_cmd_mod.cmd_plan_resolve(
        argparse.Namespace(
            patterns=["small"],
            attest=None,
            note="resolved the small cluster by applying the reviewed fix",
            confirm=True,
            force_resolve=False,
            state=None,
            lang=None,
            path=".",
            exclude=None,
        )
    )

    assert len(delegated) == 1
    assert delegated[0].patterns == ["small"]
    assert delegated[0].status == "fixed"
    # --confirm records the operator's own note verbatim; the tool must
    # not fabricate an attestation statement and validate its own text.
    assert delegated[0].attest == "resolved the small cluster by applying the reviewed fix"


def test_override_resolve_cmd_plan_load_failure_logs_warning(monkeypatch, caplog) -> None:
    import logging

    state = {"issues": {}}
    delegated: list[argparse.Namespace] = []

    def _bad_load():
        raise OSError("synthetic plan read failure")

    monkeypatch.setattr(
        override_resolve_cmd_mod,
        "command_runtime",
        lambda _args: SimpleNamespace(state=state),
    )
    monkeypatch.setattr(override_resolve_cmd_mod, "load_plan", _bad_load)
    monkeypatch.setattr(override_resolve_cmd_mod, "cmd_resolve", delegated.append)
    caplog.set_level(logging.WARNING, logger=override_resolve_cmd_mod.logger.name)

    override_resolve_cmd_mod.cmd_plan_resolve(
        argparse.Namespace(
            patterns=["unused::src/a.py::X"],
            attest="I have actually resolved this and am not gaming the score",
            note="resolved this issue by applying the reviewed fix now",
            confirm=False,
            force_resolve=False,
            state=None,
            lang=None,
            path=".",
            exclude=None,
        )
    )

    assert len(delegated) == 1
    assert any(
        record.levelno == logging.WARNING
        and "continuing without plan guards" in record.getMessage()
        and record.exc_info is not None
        for record in caplog.records
    )


def test_override_resolve_cmd_confirm_rejects_placeholder_note() -> None:
    args = argparse.Namespace(
        patterns=["unused::src/a.py::X"],
        attest=None,
        note="TBD TBD TBD",
        confirm=True,
        force_resolve=False,
        state=None,
        lang=None,
        path=".",
        exclude=None,
    )
    with pytest.raises(UsageError) as excinfo:
        override_resolve_cmd_mod.cmd_plan_resolve(args)
    message = str(excinfo.value)
    assert "--confirm requires a substantive --note" in message
    assert "or pass --confirm" not in message


def test_override_resolve_cmd_confirm_requires_note(capsys) -> None:
    args = argparse.Namespace(
        patterns=["unused::src/a.py::X"],
        attest=None,
        note=None,
        confirm=True,
        force_resolve=False,
        state=None,
        lang=None,
        path=".",
        exclude=None,
    )
    with pytest.raises(CommandError) as excinfo:
        override_resolve_cmd_mod.cmd_plan_resolve(args)
    assert excinfo.value.exit_code == EXIT_USAGE
    assert "--confirm requires --note" in str(excinfo.value)


def test_override_resolve_cmd_attest_is_recorded_as_note(monkeypatch) -> None:
    """``--attest`` is the documented alternative to ``--note``.

    A substantive attestation already states what was done, so it is recorded
    as the note when no note was supplied instead of refusing the resolve.
    """
    state = {
        "issues": {
            "i1": {"status": "open", "summary": "First", "detector": "review"},
        }
    }
    plan = {"clusters": {}}
    attestation = "Checked the call sites and removed the dead branch."
    delegated: list[argparse.Namespace] = []

    monkeypatch.setattr(
        override_resolve_cmd_mod,
        "command_runtime",
        lambda _args: SimpleNamespace(state=state),
    )
    monkeypatch.setattr(override_resolve_cmd_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(override_resolve_cmd_mod, "cmd_resolve", delegated.append)

    args = argparse.Namespace(
        patterns=["i1"],
        attest=attestation,
        note=None,
        confirm=False,
        force_resolve=False,
        state=None,
        lang=None,
        path=".",
        exclude=None,
    )
    override_resolve_cmd_mod.cmd_plan_resolve(args)

    assert len(delegated) == 1
    assert delegated[0].note == attestation
    assert delegated[0].attest == attestation
    assert args.note is None


def test_override_resolve_cmd_force_requires_note_not_just_attestation() -> None:
    """Force resolution cannot reuse --attest as the gate-override note."""
    args = argparse.Namespace(
        patterns=["i1"],
        attest="Checked the call sites and removed the dead branch.",
        note=None,
        confirm=False,
        force_resolve=True,
        state=None,
        lang=None,
        path=".",
        exclude=None,
    )
    with pytest.raises(UsageError) as excinfo:
        override_resolve_cmd_mod.cmd_plan_resolve(args)

    assert "--note is required" in str(excinfo.value)


def test_override_resolve_cmd_force_nongated_synthetic_requires_note(
    monkeypatch,
) -> None:
    """A non-gated synthetic force resolve cannot reuse --attest as its note."""
    captured: list[object] = []

    def _resolve(args, *, synthetic_ids, real_patterns, note, state=None):
        captured.append(note)
        return SimpleNamespace(status="handled", remaining_patterns=[])

    monkeypatch.setattr(
        override_resolve_cmd_mod, "resolve_workflow_patterns", _resolve
    )
    args = argparse.Namespace(
        patterns=["workflow::communicate-score"],
        attest="Checked the call sites and removed the dead branch.",
        note=None,
        confirm=False,
        force_resolve=True,
        state=None,
        lang=None,
        path=".",
        exclude=None,
    )
    with pytest.raises(UsageError) as excinfo:
        override_resolve_cmd_mod.cmd_plan_resolve(args)

    assert "--note is required" in str(excinfo.value)
    assert captured == []


def test_override_resolve_cmd_force_nongated_synthetic_records_note(
    monkeypatch,
) -> None:
    """A non-gated synthetic force resolve dispatches the explicit note."""
    captured: list[object] = []

    def _resolve(args, *, synthetic_ids, real_patterns, note, state=None):
        captured.append(note)
        return SimpleNamespace(status="handled", remaining_patterns=[])

    monkeypatch.setattr(
        override_resolve_cmd_mod, "resolve_workflow_patterns", _resolve
    )
    note = "Reviewed the score output and marked it complete."
    args = argparse.Namespace(
        patterns=["workflow::communicate-score"],
        attest="Checked the call sites and removed the dead branch.",
        note=note,
        confirm=False,
        force_resolve=True,
        state=None,
        lang=None,
        path=".",
        exclude=None,
    )
    override_resolve_cmd_mod.cmd_plan_resolve(args)

    assert captured == [note]


def test_override_resolve_cmd_resolves_state_backed_strategy_item(monkeypatch) -> None:
    strategy_id = "strategy::owner-boundary-type-safety"
    state = state_mod.empty_state()
    state["work_items"][strategy_id] = {
        "id": strategy_id,
        "status": "open",
        "detector": "strategy",
        "file": ".",
        "tier": 2,
        "confidence": "high",
        "summary": "Migrate the remaining owner-boundary compatibility seams.",
    }
    plan = {"queue_order": [strategy_id], "clusters": {}}
    delegated: list[argparse.Namespace] = []

    monkeypatch.setattr(
        override_resolve_cmd_mod,
        "command_runtime",
        lambda _args: SimpleNamespace(state=state),
    )
    monkeypatch.setattr(override_resolve_cmd_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(
        override_resolve_cmd_mod,
        "resolve_workflow_patterns",
        lambda *_args, **_kwargs: pytest.fail(
            "strategy work must use state resolution"
        ),
    )

    def resolve_state_backed_item(resolve_args: argparse.Namespace) -> None:
        delegated.append(resolve_args)
        state_mod.resolve_issues(
            state,
            strategy_id,
            resolve_args.status,
            resolve_args.note,
            attestation=resolve_args.attest,
        )

    monkeypatch.setattr(
        override_resolve_cmd_mod, "cmd_resolve", resolve_state_backed_item
    )

    override_resolve_cmd_mod.cmd_plan_resolve(
        argparse.Namespace(
            patterns=[strategy_id],
            attest="I have actually completed the owner-boundary migration and am not gaming the score.",
            note="Completed the owner-boundary migration and verified its affected callers.",
            confirm=False,
            force_resolve=False,
            state=None,
            lang=None,
            path=".",
            exclude=None,
        )
    )

    assert delegated[0].patterns == [strategy_id]
    assert state["work_items"][strategy_id]["status"] == "fixed"


def test_override_resolve_cmd_handles_synthetic_only_resolution(
    monkeypatch, capsys
) -> None:
    plan = {"queue_order": ["triage::observe"], "clusters": {}}
    calls: list[tuple[str, list[str]]] = []

    monkeypatch.setattr(resolve_workflow_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(resolve_workflow_mod, "blocked_triage_stages", lambda _plan: {})
    monkeypatch.setattr(
        workflow_resolution_mod,
        "purge_ids",
        lambda _plan, ids: calls.append(("purge", list(ids))),
    )
    monkeypatch.setattr(
        workflow_resolution_mod,
        "auto_complete_steps",
        lambda _plan: ["step complete"],
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "append_log_entry",
        lambda *_a, **_k: calls.append(("log", [])),
    )
    monkeypatch.setattr(resolve_workflow_mod, "save_plan", lambda *_a, **_k: None)

    args = argparse.Namespace(
        patterns=["triage::observe"],
        attest=None,
        note=None,
        confirm=False,
        force_resolve=False,
        state=None,
        lang=None,
        path=".",
        exclude=None,
    )
    override_resolve_cmd_mod.cmd_plan_resolve(args)
    out = capsys.readouterr().out
    assert "Resolved: triage::observe" in out
    assert ("purge", ["triage::observe"]) in calls


def test_cmd_plan_resolve_refuses_unknown_workflow_synthetic(
    monkeypatch, capsys
) -> None:
    """An unknown ``workflow::`` id is bad input, never a silent ``Resolved:``."""
    plan = {"queue_order": ["triage::observe"], "clusters": {}}
    calls: list[tuple[str, list[str]]] = []

    monkeypatch.setattr(resolve_workflow_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(resolve_workflow_mod, "blocked_triage_stages", lambda _plan: {})
    monkeypatch.setattr(
        workflow_resolution_mod,
        "purge_ids",
        lambda _plan, ids: calls.append(("purge", list(ids))),
    )
    monkeypatch.setattr(
        workflow_resolution_mod,
        "auto_complete_steps",
        lambda _plan: ["step complete"],
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "append_log_entry",
        lambda *_a, **_k: calls.append(("log", [])),
    )
    monkeypatch.setattr(resolve_workflow_mod, "save_plan", lambda *_a, **_k: None)

    args = argparse.Namespace(
        patterns=["workflow::bogus"],
        attest=None,
        note=None,
        confirm=False,
        force_resolve=False,
        state=None,
        lang=None,
        path=".",
        exclude=None,
    )
    with pytest.raises(UsageError, match="workflow::bogus") as excinfo:
        override_resolve_cmd_mod.cmd_plan_resolve(args)

    assert excinfo.value.exit_code == EXIT_USAGE
    assert calls == []
    assert capsys.readouterr().out == ""
    assert plan == {"queue_order": ["triage::observe"], "clusters": {}}


@pytest.mark.parametrize(
    "bogus_id", ["triage::bogus", "subjective::bogus", "strategy::bogus"]
)
def test_resolve_workflow_patterns_refuses_every_unknown_synthetic_prefix(
    monkeypatch, capsys, bogus_id
) -> None:
    """All four synthetic prefixes share the refusal, not just ``workflow::``."""
    plan = {"queue_order": [], "clusters": {}}
    calls: list[tuple[str, list[str]]] = []

    monkeypatch.setattr(resolve_workflow_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(
        workflow_resolution_mod,
        "purge_ids",
        lambda _plan, ids: calls.append(("purge", list(ids))),
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "append_log_entry",
        lambda *_a, **_k: calls.append(("log", [])),
    )
    monkeypatch.setattr(resolve_workflow_mod, "save_plan", lambda *_a, **_k: None)

    args = argparse.Namespace(
        force_resolve=False, state=None, lang=None, path=".", exclude=None
    )
    with pytest.raises(UsageError, match=bogus_id):
        resolve_workflow_mod.resolve_workflow_patterns(
            args,
            synthetic_ids=[bogus_id],
            real_patterns=[],
            note=None,
        )

    assert calls == []
    assert "Resolved:" not in capsys.readouterr().out


def test_resolve_workflow_patterns_refuses_mixed_batch_atomically(
    monkeypatch, capsys
) -> None:
    """One bad literal in a batch refuses all of it: no purge, no log, no print."""
    plan = {
        "queue_order": ["workflow::run-scan"],
        "clusters": {},
        "refresh_state": {"postflight_scan_completed_at_scan_count": 1},
    }
    calls: list[tuple[str, list[str]]] = []

    monkeypatch.setattr(resolve_workflow_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(resolve_workflow_mod, "blocked_triage_stages", lambda _plan: {})
    monkeypatch.setattr(
        workflow_resolution_mod,
        "purge_ids",
        lambda _plan, ids: calls.append(("purge", list(ids))),
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "append_log_entry",
        lambda *_a, **_k: calls.append(("log", [])),
    )
    monkeypatch.setattr(resolve_workflow_mod, "save_plan", lambda *_a, **_k: None)

    args = argparse.Namespace(
        force_resolve=False, state=None, lang=None, path=".", exclude=None
    )
    with pytest.raises(UsageError, match="workflow::bogus"):
        resolve_workflow_mod.resolve_workflow_patterns(
            args,
            synthetic_ids=[
                "workflow::run-scan",
                "workflow::bogus",
            ],
            real_patterns=[],
            note=None,
        )

    assert calls == []
    assert plan["queue_order"] == ["workflow::run-scan"]
    assert "Resolved:" not in capsys.readouterr().out


def test_resolve_workflow_patterns_resolves_skipped_only_synthetic(
    monkeypatch, capsys
) -> None:
    """A synthetic living only in ``skipped`` is plan-known and still resolves."""
    plan = {
        "queue_order": [],
        "skipped": {"workflow::run-scan": {"kind": "temporary"}},
        "clusters": {},
        "refresh_state": {"postflight_scan_completed_at_scan_count": 0},
    }
    calls: list[tuple[str, list[str]]] = []

    monkeypatch.setattr(resolve_workflow_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(resolve_workflow_mod, "blocked_triage_stages", lambda _plan: {})
    monkeypatch.setattr(
        workflow_resolution_mod,
        "purge_ids",
        lambda _plan, ids: calls.append(("purge", list(ids))),
    )
    monkeypatch.setattr(
        workflow_resolution_mod,
        "auto_complete_steps",
        lambda _plan: [],
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "append_log_entry",
        lambda *_a, **_k: calls.append(("log", [])),
    )
    monkeypatch.setattr(resolve_workflow_mod, "save_plan", lambda *_a, **_k: None)
    monkeypatch.setattr(
        resolve_workflow_mod, "queue_boundary_ready", lambda *_a, **_k: False
    )

    args = argparse.Namespace(
        force_resolve=False, state=None, lang=None, path=".", exclude=None
    )
    outcome = resolve_workflow_mod.resolve_workflow_patterns(
        args,
        synthetic_ids=["workflow::run-scan"],
        real_patterns=[],
        note=None,
    )

    assert outcome.status == "handled"
    assert ("purge", ["workflow::run-scan"]) in calls
    assert "Resolved: workflow::run-scan" in capsys.readouterr().out


def test_resolve_workflow_patterns_resolves_promoted_only_synthetic(
    monkeypatch, capsys
) -> None:
    """A synthetic living only in ``promoted_ids`` is plan-known: ``purge_ids``
    prunes it via ``prune_promoted_ids`` outside its counting loop, so the
    resolvable set must include it."""
    plan = {
        "queue_order": [],
        "promoted_ids": ["workflow::run-scan"],
        "clusters": {},
        "refresh_state": {"postflight_scan_completed_at_scan_count": 0},
    }
    calls: list[tuple[str, list[str]]] = []

    monkeypatch.setattr(resolve_workflow_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(resolve_workflow_mod, "blocked_triage_stages", lambda _plan: {})
    monkeypatch.setattr(
        workflow_resolution_mod,
        "purge_ids",
        lambda _plan, ids: calls.append(("purge", list(ids))),
    )
    monkeypatch.setattr(
        workflow_resolution_mod,
        "auto_complete_steps",
        lambda _plan: [],
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "append_log_entry",
        lambda *_a, **_k: calls.append(("log", [])),
    )
    monkeypatch.setattr(resolve_workflow_mod, "save_plan", lambda *_a, **_k: None)
    monkeypatch.setattr(
        resolve_workflow_mod, "queue_boundary_ready", lambda *_a, **_k: False
    )

    args = argparse.Namespace(
        force_resolve=False, state=None, lang=None, path=".", exclude=None
    )
    outcome = resolve_workflow_mod.resolve_workflow_patterns(
        args,
        synthetic_ids=["workflow::run-scan"],
        real_patterns=[],
        note=None,
    )

    assert outcome.status == "handled"
    assert ("purge", ["workflow::run-scan"]) in calls


def test_resolve_workflow_patterns_resolves_cluster_member_synthetic(
    monkeypatch, capsys
) -> None:
    """A synthetic living only in a cluster's ``issue_ids`` is plan-known —
    the same membership ``purge_ids`` cleans — so it still resolves."""
    plan = {
        "queue_order": [],
        "clusters": {"c0": {"issue_ids": ["workflow::run-scan"]}},
        "refresh_state": {"postflight_scan_completed_at_scan_count": 0},
    }
    calls: list[tuple[str, list[str]]] = []

    monkeypatch.setattr(resolve_workflow_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(resolve_workflow_mod, "blocked_triage_stages", lambda _plan: {})
    monkeypatch.setattr(
        workflow_resolution_mod,
        "purge_ids",
        lambda _plan, ids: calls.append(("purge", list(ids))),
    )
    monkeypatch.setattr(
        workflow_resolution_mod,
        "auto_complete_steps",
        lambda _plan: [],
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "append_log_entry",
        lambda *_a, **_k: calls.append(("log", [])),
    )
    monkeypatch.setattr(resolve_workflow_mod, "save_plan", lambda *_a, **_k: None)
    monkeypatch.setattr(
        resolve_workflow_mod, "queue_boundary_ready", lambda *_a, **_k: False
    )

    args = argparse.Namespace(
        force_resolve=False, state=None, lang=None, path=".", exclude=None
    )
    outcome = resolve_workflow_mod.resolve_workflow_patterns(
        args,
        synthetic_ids=["workflow::run-scan"],
        real_patterns=[],
        note=None,
    )

    assert outcome.status == "handled"
    assert ("purge", ["workflow::run-scan"]) in calls


def test_cmd_plan_resolve_refuses_mixed_real_and_synthetic_batch(
    monkeypatch, capsys
) -> None:
    """A bogus synthetic id in a batch with a real pattern refuses the whole
    batch: the real issues are not resolved either."""
    plan = {
        "queue_order": ["workflow::run-scan"],
        "clusters": {},
        "refresh_state": {"postflight_scan_completed_at_scan_count": 1},
    }
    calls: list[tuple[str, list[str]]] = []
    resolve_calls: list[argparse.Namespace] = []

    monkeypatch.setattr(resolve_workflow_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(resolve_workflow_mod, "blocked_triage_stages", lambda _plan: {})
    monkeypatch.setattr(
        workflow_resolution_mod,
        "purge_ids",
        lambda _plan, ids: calls.append(("purge", list(ids))),
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "append_log_entry",
        lambda *_a, **_k: calls.append(("log", [])),
    )
    monkeypatch.setattr(resolve_workflow_mod, "save_plan", lambda *_a, **_k: None)
    monkeypatch.setattr(
        override_resolve_cmd_mod,
        "cmd_resolve",
        lambda resolve_args: resolve_calls.append(resolve_args),
    )

    args = argparse.Namespace(
        patterns=["workflow::run-scan", "unused::a", "workflow::bogus"],
        attest="I have actually completed the fixes and am not gaming the score.",
        note="Verified each finding against the code and applied the fixes.",
        confirm=False,
        force_resolve=False,
        state=None,
        lang=None,
        path=".",
        exclude=None,
    )
    with pytest.raises(UsageError, match="workflow::bogus"):
        override_resolve_cmd_mod.cmd_plan_resolve(args)

    assert calls == []
    assert resolve_calls == []
    assert plan["queue_order"] == ["workflow::run-scan"]
    assert capsys.readouterr().out == ""


def test_resolve_workflow_patterns_resolves_recorded_unconfirmed_triage_stage(
    monkeypatch, capsys
) -> None:
    """A ``triage::<stage>`` recorded unconfirmed in ``epic_triage_meta`` but
    absent from ``queue_order`` is still a live resolve target."""
    plan = {
        "queue_order": [],
        "clusters": {},
        "epic_triage_meta": {
            "triage_stages": {
                "observe": {"report": "noted", "timestamp": "2026-01-01"}
            }
        },
    }
    calls: list[tuple[str, list[str]]] = []

    monkeypatch.setattr(resolve_workflow_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(resolve_workflow_mod, "blocked_triage_stages", lambda _plan: {})
    monkeypatch.setattr(
        workflow_resolution_mod,
        "purge_ids",
        lambda _plan, ids: calls.append(("purge", list(ids))),
    )
    monkeypatch.setattr(
        workflow_resolution_mod,
        "auto_complete_steps",
        lambda _plan: [],
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "append_log_entry",
        lambda *_a, **_k: calls.append(("log", [])),
    )
    monkeypatch.setattr(resolve_workflow_mod, "save_plan", lambda *_a, **_k: None)
    monkeypatch.setattr(
        resolve_workflow_mod, "queue_boundary_ready", lambda *_a, **_k: False
    )

    args = argparse.Namespace(
        force_resolve=False, state=None, lang=None, path=".", exclude=None
    )
    outcome = resolve_workflow_mod.resolve_workflow_patterns(
        args,
        synthetic_ids=["triage::observe"],
        real_patterns=[],
        note=None,
    )

    assert outcome.status == "handled"
    assert ("purge", ["triage::observe"]) in calls
    assert "Resolved: triage::observe" in capsys.readouterr().out


def test_resolve_workflow_patterns_refusal_leaves_drained_plan_untouched(
    monkeypatch, capsys
) -> None:
    """Refusing an unknown id fires no purge, log, reconcile, or transition —
    even on a drained queue where reconcile would otherwise run."""
    plan = {
        "queue_order": [],
        "clusters": {},
        "epic_triage_meta": {"triage_stages": {}},
        "scan_count_at_plan_start": 9,
    }
    snapshot = copy.deepcopy(plan)
    calls: list[str] = []

    monkeypatch.setattr(resolve_workflow_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(
        workflow_resolution_mod,
        "purge_ids",
        lambda *_a, **_k: calls.append("purge"),
    )
    monkeypatch.setattr(
        workflow_resolution_mod,
        "auto_complete_steps",
        lambda *_a, **_k: calls.append("steps") or [],
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "append_log_entry",
        lambda *_a, **_k: calls.append("log"),
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "save_plan",
        lambda *_a, **_k: calls.append("save"),
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "queue_boundary_ready",
        lambda *_a, **_k: calls.append("boundary_ready") or True,
    )
    monkeypatch.setattr(
        resolve_workflow_mod, "state_path", lambda _args: Path("state.json")
    )
    monkeypatch.setattr(
        resolve_workflow_mod.state_mod,
        "load_state",
        lambda _path: calls.append("load_state") or {},
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "has_open_review_issues",
        lambda *_a, **_k: calls.append("open_review") or False,
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "reconcile_plan",
        lambda *_a, **_k: calls.append("reconcile"),
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "maybe_append_execution_drain",
        lambda *_a, **_k: calls.append("drain"),
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "maybe_append_entered_planning",
        lambda *_a, **_k: calls.append("planning"),
    )
    args = argparse.Namespace(
        force_resolve=False, state=None, lang=None, path=".", exclude=None
    )
    with pytest.raises(UsageError, match="workflow::bogus"):
        resolve_workflow_mod.resolve_workflow_patterns(
            args,
            synthetic_ids=["workflow::bogus"],
            real_patterns=[],
            note=None,
        )

    assert calls == []
    assert plan == snapshot
    assert capsys.readouterr().out == ""


def test_resolve_workflow_patterns_expands_glob_synthetic_pattern(
    monkeypatch, capsys
) -> None:
    """``workflow::*`` expands against the resolvable set — ``plan resolve``
    advertises glob matching, and ``plan skip`` already resolves the same
    shape via ``resolve_ids_from_patterns``."""
    from amussis.base.exception_sets import UsageError as _UsageError

    plan = {
        "queue_order": [
            "workflow::communicate-score",
            "workflow::import-scores",
            "unused::src/a.py::x",
        ],
        "clusters": {},
        "refresh_state": {"postflight_scan_completed_at_scan_count": 1},
    }
    calls: list[tuple[str, list[str]]] = []

    monkeypatch.setattr(resolve_workflow_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(resolve_workflow_mod, "blocked_triage_stages", lambda _plan: {})
    monkeypatch.setattr(
        workflow_resolution_mod,
        "purge_ids",
        lambda _plan, ids: calls.append(("purge", list(ids))),
    )
    monkeypatch.setattr(
        workflow_resolution_mod, "auto_complete_steps", lambda _plan: []
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "append_log_entry",
        lambda *_a, **_k: calls.append(("log", [])),
    )
    monkeypatch.setattr(resolve_workflow_mod, "save_plan", lambda *_a, **_k: None)
    monkeypatch.setattr(
        resolve_workflow_mod, "queue_boundary_ready", lambda *_a, **_k: False
    )

    args = argparse.Namespace(
        force_resolve=False, state=None, lang=None, path=".", exclude=None
    )
    resolve_workflow_mod.resolve_workflow_patterns(
        args,
        synthetic_ids=["workflow::*"],
        real_patterns=[],
        note=None,
    )

    assert ("purge", ["workflow::communicate-score", "workflow::import-scores"]) in calls

    with pytest.raises(_UsageError, match="review --prepare"):
        resolve_workflow_mod.resolve_workflow_patterns(
            args,
            synthetic_ids=["subjective::*"],
            real_patterns=[],
            note=None,
        )


def test_cmd_plan_resolve_expands_synthetic_glob(
    monkeypatch, capsys
) -> None:
    """End to end through the command: the glob resolves every live id."""
    plan = {
        "queue_order": ["workflow::communicate-score", "workflow::import-scores"],
        "clusters": {},
        "refresh_state": {"postflight_scan_completed_at_scan_count": 1},
    }
    calls: list[tuple[str, list[str]]] = []

    monkeypatch.setattr(resolve_workflow_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(resolve_workflow_mod, "blocked_triage_stages", lambda _plan: {})
    monkeypatch.setattr(
        workflow_resolution_mod,
        "purge_ids",
        lambda _plan, ids: calls.append(("purge", list(ids))),
    )
    monkeypatch.setattr(
        workflow_resolution_mod, "auto_complete_steps", lambda _plan: []
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "append_log_entry",
        lambda *_a, **_k: calls.append(("log", [])),
    )
    monkeypatch.setattr(resolve_workflow_mod, "save_plan", lambda *_a, **_k: None)
    monkeypatch.setattr(
        resolve_workflow_mod, "queue_boundary_ready", lambda *_a, **_k: False
    )

    args = argparse.Namespace(
        patterns=["workflow::*"],
        attest=None,
        note=None,
        confirm=False,
        force_resolve=False,
        state=None,
        lang=None,
        path=".",
        exclude=None,
    )
    override_resolve_cmd_mod.cmd_plan_resolve(args)

    assert ("purge", ["workflow::communicate-score", "workflow::import-scores"]) in calls
    out = capsys.readouterr().out
    assert "Resolved: workflow::communicate-score" in out


def test_resolve_workflow_patterns_refuses_glob_matching_nothing(
    monkeypatch, capsys
) -> None:
    """A glob that matches no resolvable id is bad input, and the refusal
    names the pattern the caller typed."""
    plan = {"queue_order": ["workflow::communicate-score"], "clusters": {}}
    calls: list[tuple[str, list[str]]] = []

    monkeypatch.setattr(resolve_workflow_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(
        workflow_resolution_mod,
        "purge_ids",
        lambda _plan, ids: calls.append(("purge", list(ids))),
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "append_log_entry",
        lambda *_a, **_k: calls.append(("log", [])),
    )
    monkeypatch.setattr(resolve_workflow_mod, "save_plan", lambda *_a, **_k: None)

    args = argparse.Namespace(
        force_resolve=False, state=None, lang=None, path=".", exclude=None
    )
    with pytest.raises(UsageError, match=r"workflow::bogus\*") as excinfo:
        resolve_workflow_patterns = resolve_workflow_mod.resolve_workflow_patterns
        resolve_workflow_patterns(
            args,
            synthetic_ids=["workflow::bogus*"],
            real_patterns=[],
            note=None,
        )

    assert excinfo.value.exit_code == EXIT_USAGE
    assert calls == []
    assert capsys.readouterr().out == ""
    assert plan == {"queue_order": ["workflow::communicate-score"], "clusters": {}}


def test_cmd_plan_resolve_glob_matching_nothing_refuses_on_stderr_only(
    monkeypatch, capsys
) -> None:
    """Command-level: a glob matching nothing is rc 2, stdout empty."""
    plan = {"queue_order": ["workflow::communicate-score"], "clusters": {}}
    calls: list[tuple[str, list[str]]] = []

    monkeypatch.setattr(resolve_workflow_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(
        workflow_resolution_mod,
        "purge_ids",
        lambda _plan, ids: calls.append(("purge", list(ids))),
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "append_log_entry",
        lambda *_a, **_k: calls.append(("log", [])),
    )
    monkeypatch.setattr(resolve_workflow_mod, "save_plan", lambda *_a, **_k: None)

    args = argparse.Namespace(
        patterns=["workflow::bogus*"],
        attest=None,
        note=None,
        confirm=False,
        force_resolve=False,
        state=None,
        lang=None,
        path=".",
        exclude=None,
    )
    with pytest.raises(UsageError, match=r"workflow::bogus\*") as excinfo:
        override_resolve_cmd_mod.cmd_plan_resolve(args)

    assert excinfo.value.exit_code == EXIT_USAGE
    assert calls == []
    assert capsys.readouterr().out == ""


def test_resolve_workflow_patterns_glob_and_literal_dedupe_first_seen(
    monkeypatch, capsys
) -> None:
    """A literal repeated by a glob is purged once, in first-seen order."""
    plan = {
        "queue_order": ["workflow::communicate-score", "workflow::import-scores"],
        "clusters": {},
        "refresh_state": {"postflight_scan_completed_at_scan_count": 1},
    }
    calls: list[tuple[str, list[str]]] = []

    monkeypatch.setattr(resolve_workflow_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(resolve_workflow_mod, "blocked_triage_stages", lambda _plan: {})
    monkeypatch.setattr(
        workflow_resolution_mod,
        "purge_ids",
        lambda _plan, ids: calls.append(("purge", list(ids))),
    )
    monkeypatch.setattr(
        workflow_resolution_mod, "auto_complete_steps", lambda _plan: []
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "append_log_entry",
        lambda *_a, **_k: calls.append(("log", [])),
    )
    monkeypatch.setattr(resolve_workflow_mod, "save_plan", lambda *_a, **_k: None)
    monkeypatch.setattr(
        resolve_workflow_mod, "queue_boundary_ready", lambda *_a, **_k: False
    )

    args = argparse.Namespace(
        force_resolve=False, state=None, lang=None, path=".", exclude=None
    )
    resolve_workflow_mod.resolve_workflow_patterns(
        args,
        synthetic_ids=["workflow::communicate-score", "workflow::*"],
        real_patterns=[],
        note=None,
    )

    assert ("purge", ["workflow::communicate-score", "workflow::import-scores"]) in calls


def test_resolve_workflow_patterns_triage_gate_blocks_and_logs(
    monkeypatch, capsys
) -> None:
    plan = {
        "queue_order": [resolve_workflow_mod.WORKFLOW_CREATE_PLAN_ID],
        "epic_triage_meta": {"triage_stages": {}},
    }
    logs: list[tuple[str, dict]] = []
    injected: list[bool] = []

    monkeypatch.setattr(resolve_workflow_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(resolve_workflow_mod, "blocked_triage_stages", lambda _plan: {})
    monkeypatch.setattr(
        workflow_resolution_mod, "has_triage_in_queue", lambda _plan: False
    )
    monkeypatch.setattr(
        workflow_resolution_mod,
        "inject_triage_stages",
        lambda _plan: injected.append(True),
    )
    monkeypatch.setattr(resolve_workflow_mod, "save_plan", lambda *_a, **_k: None)
    monkeypatch.setattr(
        resolve_workflow_mod,
        "append_log_entry",
        lambda _plan, action, **kwargs: logs.append((action, kwargs)),
    )

    args = argparse.Namespace(
        force_resolve=False, state=None, lang=None, path=".", exclude=None
    )
    outcome = resolve_workflow_mod.resolve_workflow_patterns(
        args,
        synthetic_ids=[resolve_workflow_mod.WORKFLOW_CREATE_PLAN_ID],
        real_patterns=[],
        note=None,
    )
    out = capsys.readouterr().out

    assert outcome.status == "blocked"
    assert outcome.remaining_patterns == []
    assert "triage not complete" in out
    assert "Remaining stages:" in out
    assert injected == [True]
    assert any(action == "workflow_blocked" for action, _ in logs)


def test_resolve_workflow_patterns_force_resolve_requires_a_note(
    monkeypatch, capsys
) -> None:
    plan = {
        "queue_order": [resolve_workflow_mod.WORKFLOW_CREATE_PLAN_ID],
        "epic_triage_meta": {"triage_stages": {}},
    }
    monkeypatch.setattr(resolve_workflow_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(resolve_workflow_mod, "blocked_triage_stages", lambda _plan: {})
    monkeypatch.setattr(workflow_resolution_mod, "has_triage_in_queue", lambda _plan: True)
    monkeypatch.setattr(resolve_workflow_mod, "save_plan", lambda *_a, **_k: None)
    monkeypatch.setattr(
        resolve_workflow_mod, "append_log_entry", lambda *_a, **_k: None
    )

    args = argparse.Namespace(
        force_resolve=True, state=None, lang=None, path=".", exclude=None
    )
    outcome = resolve_workflow_mod.resolve_workflow_patterns(
        args,
        synthetic_ids=[resolve_workflow_mod.WORKFLOW_CREATE_PLAN_ID],
        real_patterns=[],
        note="",
    )
    out = capsys.readouterr().out

    assert outcome.status == "blocked"
    assert "--force-resolve still requires a non-empty --note" in out


def test_resolve_workflow_patterns_scan_gate_blocks_without_new_scan(
    monkeypatch, capsys
) -> None:
    plan = {
        "queue_order": [WORKFLOW_SCORE_CHECKPOINT_ID],
        "epic_triage_meta": {
            "triage_stages": {},
            "last_completed_at": "2026-03-09T00:00:00+00:00",
        },
        "scan_count_at_plan_start": 9,
        "scan_gate_skipped": False,
    }
    logs: list[tuple[str, dict]] = []

    monkeypatch.setattr(resolve_workflow_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(resolve_workflow_mod, "blocked_triage_stages", lambda _plan: {})
    monkeypatch.setattr(resolve_workflow_mod, "save_plan", lambda *_a, **_k: None)
    monkeypatch.setattr(
        resolve_workflow_mod, "state_path", lambda _args: Path("state.json")
    )
    monkeypatch.setattr(
        resolve_workflow_mod.state_mod, "load_state", lambda _path: {"scan_count": 9}
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "append_log_entry",
        lambda _plan, action, **kwargs: logs.append((action, kwargs)),
    )

    args = argparse.Namespace(
        force_resolve=False, state=None, lang=None, path=".", exclude=None
    )
    outcome = resolve_workflow_mod.resolve_workflow_patterns(
        args,
        synthetic_ids=[WORKFLOW_SCORE_CHECKPOINT_ID],
        real_patterns=[],
        note=None,
    )
    out = capsys.readouterr().out

    assert outcome.status == "blocked"
    assert "no scan has run this cycle" in out
    assert "amussis scan" in out
    assert any(action == "scan_gate_blocked" for action, _ in logs)


def test_resolve_workflow_patterns_reconciles_when_create_plan_drains_queue(
    monkeypatch,
) -> None:
    plan = {
        "queue_order": [resolve_workflow_mod.WORKFLOW_CREATE_PLAN_ID],
        "epic_triage_meta": {
            "triage_stages": {},
            "last_completed_at": "2026-03-09T00:00:00+00:00",
        },
        "scan_count_at_plan_start": 9,
    }
    state_data = {"scan_count": 10, "subjective_integrity": {"target_score": 96.0}}
    seen: list[object] = []

    monkeypatch.setattr(resolve_workflow_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(resolve_workflow_mod, "blocked_triage_stages", lambda _plan: {})
    monkeypatch.setattr(
        resolve_workflow_mod, "save_plan", lambda *_a, **_k: seen.append("save")
    )
    monkeypatch.setattr(
        resolve_workflow_mod, "state_path", lambda _args: Path("state.json")
    )
    monkeypatch.setattr(
        resolve_workflow_mod.state_mod,
        "load_state",
        lambda _path: state_data,
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "append_log_entry",
        lambda *_a, **_k: None,
    )
    monkeypatch.setattr(
        resolve_workflow_mod, "queue_boundary_ready", lambda *_a, **_k: True
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "has_open_review_issues",
        lambda *_a, **_k: True,
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "target_strict_for_state",
        lambda state, config=None: seen.append(("target", state, config)) or 96.0,
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "reconcile_plan",
        lambda _plan, _state, *, target_strict: seen.append(
            (
                "reconcile",
                list(_plan.get("queue_order", [])),
                target_strict,
                _plan.get("refresh_state", {}).get("workflow_plan_just_resolved"),
            )
        )
        or type(
            "Result",
            (),
            {"lifecycle_phase_changed": False, "lifecycle_phase": "triage"},
        )(),
    )

    args = argparse.Namespace(
        force_resolve=False,
        state=None,
        lang=None,
        path=".",
        exclude=None,
        runtime=SimpleNamespace(config={"target_strict_score": 55}),
    )
    outcome = resolve_workflow_mod.resolve_workflow_patterns(
        args,
        synthetic_ids=[resolve_workflow_mod.WORKFLOW_CREATE_PLAN_ID],
        real_patterns=[],
        note="Detailed workflow completion note",
    )

    assert outcome.status == "handled"
    assert ("target", state_data, {"target_strict_score": 55}) in seen
    assert (
        "reconcile",
        [],
        96.0,
        True,
    ) in seen


def test_resolve_workflow_reconciles_when_remaining_queued_id_is_closed(
    monkeypatch, tmp_path
) -> None:
    """A queued id already closed in state must not hold the drain gate.

    Resolving the workflow item drains the served queue even though a
    closed record still sits in ``queue_order``: reconcile runs, the
    create-plan sentinel is set, and the execution drain is appended.
    """
    plan = {
        "queue_order": [
            resolve_workflow_mod.WORKFLOW_CREATE_PLAN_ID,
            "unused::a",
        ],
        "epic_triage_meta": {
            "triage_stages": {},
            "last_completed_at": "2026-03-09T00:00:00+00:00",
        },
        "scan_count_at_plan_start": 9,
    }
    closed_issue = {
        "id": "unused::a",
        "detector": "unused",
        "status": "fixed",
        "file": "src/a.py",
        "tier": 1,
        "confidence": "high",
        "summary": "unused::a",
        "detail": {},
    }
    state_data = {
        "scan_count": 10,
        "subjective_integrity": {"target_score": 96.0},
        "issues": {"unused::a": closed_issue},
    }
    seen: list[object] = []

    monkeypatch.setattr(resolve_workflow_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(resolve_workflow_mod, "blocked_triage_stages", lambda _plan: {})
    monkeypatch.setattr(resolve_workflow_mod, "save_plan", lambda *_a, **_k: None)
    monkeypatch.setattr(
        resolve_workflow_mod, "state_path", lambda _args: tmp_path / "state.json"
    )
    monkeypatch.setattr(
        resolve_workflow_mod.state_mod, "load_state", lambda _path: state_data
    )
    monkeypatch.setattr(
        resolve_workflow_mod, "append_log_entry", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        resolve_workflow_mod, "has_open_review_issues", lambda *_a, **_k: True
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "target_strict_for_state",
        lambda state, config=None: 96.0,
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "reconcile_plan",
        lambda _plan, _state, *, target_strict, **_k: seen.append(
            ("reconcile", list(_plan.get("queue_order", [])))
        ),
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "maybe_append_execution_drain",
        lambda *_a, **_k: seen.append("drain"),
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "maybe_append_entered_planning",
        lambda *_a, **_k: seen.append("planning"),
    )

    args = argparse.Namespace(
        force_resolve=False, state=None, lang=None, path=".", exclude=None
    )
    outcome = resolve_workflow_mod.resolve_workflow_patterns(
        args,
        synthetic_ids=[resolve_workflow_mod.WORKFLOW_CREATE_PLAN_ID],
        real_patterns=[],
        note="done",
    )

    assert outcome.status == "handled"
    assert ("reconcile", ["unused::a"]) in seen
    assert plan["refresh_state"]["workflow_plan_just_resolved"] is True
    assert "drain" in seen


def test_resolve_workflow_holds_drain_for_absent_id_with_unreadable_sibling(
    monkeypatch, tmp_path
) -> None:
    """An absent queued id beside an unreadable sibling state stays held."""
    (tmp_path / "state-rust.json").write_text("not json", encoding="utf-8")
    plan = {
        "queue_order": [
            resolve_workflow_mod.WORKFLOW_CREATE_PLAN_ID,
            "unused::foreign",
        ],
        "epic_triage_meta": {
            "triage_stages": {},
            "last_completed_at": "2026-03-09T00:00:00+00:00",
        },
        "scan_count_at_plan_start": 9,
    }
    state_data = {"scan_count": 10, "issues": {}}
    seen: list[object] = []

    monkeypatch.setattr(resolve_workflow_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(resolve_workflow_mod, "blocked_triage_stages", lambda _plan: {})
    monkeypatch.setattr(resolve_workflow_mod, "save_plan", lambda *_a, **_k: None)
    monkeypatch.setattr(
        resolve_workflow_mod, "state_path", lambda _args: tmp_path / "state.json"
    )
    monkeypatch.setattr(
        resolve_workflow_mod.state_mod, "load_state", lambda _path: state_data
    )
    monkeypatch.setattr(
        resolve_workflow_mod, "append_log_entry", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "reconcile_plan",
        lambda *_a, **_k: seen.append("reconcile"),
    )
    monkeypatch.setattr(
        resolve_workflow_mod,
        "maybe_append_execution_drain",
        lambda *_a, **_k: seen.append("drain"),
    )

    args = argparse.Namespace(
        force_resolve=False, state=None, lang=None, path=".", exclude=None
    )
    outcome = resolve_workflow_mod.resolve_workflow_patterns(
        args,
        synthetic_ids=[resolve_workflow_mod.WORKFLOW_CREATE_PLAN_ID],
        real_patterns=[],
        note="done",
    )

    assert outcome.status == "handled"
    assert seen == []
    assert "workflow_plan_just_resolved" not in plan.get("refresh_state", {})


def test_cmd_plan_resolve_workflow_gate_integration_paths(monkeypatch, capsys) -> None:
    """Command-level workflow gating smoke: triage block, missing forced note, scan gate."""
    current_plan: dict = {}
    state = {"scan_count": 0}
    resolve_calls: list[argparse.Namespace] = []

    monkeypatch.setattr(resolve_workflow_mod, "load_plan", lambda: current_plan)
    monkeypatch.setattr(resolve_workflow_mod, "blocked_triage_stages", lambda _plan: {})
    monkeypatch.setattr(workflow_resolution_mod, "has_triage_in_queue", lambda _plan: True)
    monkeypatch.setattr(resolve_workflow_mod, "save_plan", lambda *_a, **_k: None)
    monkeypatch.setattr(
        resolve_workflow_mod, "append_log_entry", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        resolve_workflow_mod, "state_path", lambda _args: Path("state.json")
    )
    monkeypatch.setattr(
        resolve_workflow_mod.state_mod, "load_state", lambda _path: state
    )
    monkeypatch.setattr(
        override_resolve_cmd_mod,
        "cmd_resolve",
        lambda resolve_args: resolve_calls.append(resolve_args),
    )

    current_plan = {
        "queue_order": [resolve_workflow_mod.WORKFLOW_CREATE_PLAN_ID],
        "epic_triage_meta": {"triage_stages": {}},
    }
    with pytest.raises(CommandError) as excinfo:
        override_resolve_cmd_mod.cmd_plan_resolve(
            argparse.Namespace(
                patterns=[resolve_workflow_mod.WORKFLOW_CREATE_PLAN_ID],
                attest=None,
                note=None,
                confirm=False,
                force_resolve=False,
                state=None,
                lang=None,
                path=".",
                exclude=None,
            )
        )
    assert excinfo.value.exit_code == 3
    out_triage = capsys.readouterr().out

    current_plan = {
        "queue_order": [resolve_workflow_mod.WORKFLOW_CREATE_PLAN_ID],
        "epic_triage_meta": {"triage_stages": {}},
    }
    with pytest.raises(CommandError) as excinfo:
        override_resolve_cmd_mod.cmd_plan_resolve(
            argparse.Namespace(
                patterns=[resolve_workflow_mod.WORKFLOW_CREATE_PLAN_ID],
                attest=None,
                note=None,
                confirm=False,
                force_resolve=True,
                state=None,
                lang=None,
                path=".",
                exclude=None,
            )
        )
    assert excinfo.value.exit_code == 2
    assert "--note is required" in str(excinfo.value)
    out_short = capsys.readouterr().out

    current_plan = {
        "queue_order": [WORKFLOW_SCORE_CHECKPOINT_ID],
        "epic_triage_meta": {
            "triage_stages": {},
            "last_completed_at": "2026-03-09T00:00:00+00:00",
        },
        "scan_count_at_plan_start": 4,
        "scan_gate_skipped": False,
    }
    state["scan_count"] = 4
    with pytest.raises(CommandError) as excinfo:
        override_resolve_cmd_mod.cmd_plan_resolve(
            argparse.Namespace(
                patterns=[WORKFLOW_SCORE_CHECKPOINT_ID],
                attest=None,
                note=None,
                confirm=False,
                force_resolve=False,
                state=None,
                lang=None,
                path=".",
                exclude=None,
            )
        )
    assert excinfo.value.exit_code == 3
    out_scan = capsys.readouterr().out

    assert "triage not complete" in out_triage
    assert out_short == ""
    assert "no scan has run this cycle" in out_scan
    assert resolve_calls == []


def test_plan_note_records_investigation_on_open_review_items(monkeypatch, capsys) -> None:
    """``plan note`` must satisfy the review nag it is pointed at.

    ``status`` reports how many open review work items nobody has looked at and
    now names ``plan note`` as the way to record one. Before this the field had
    no production writer, so the count could never fall and the hint was a dead
    end. Non-review items keep the old plan-only behaviour.
    """
    review_item = {"id": "review::a", "status": "open", "detector": "review"}
    closed_item = {"id": "review::b", "status": "closed", "detector": "review"}
    plain_item = {"id": "unused::src/x.py::X", "status": "open", "detector": "unused"}
    state = {
        "scan_source": "scan",
        "work_items": {"review::a": review_item, "review::b": closed_item,
                       "unused::src/x.py::X": plain_item},
    }
    plan: dict = {}

    monkeypatch.setattr(
        override_misc_mod, "command_runtime",
        lambda _args: SimpleNamespace(state=state),
    )
    monkeypatch.setattr(override_misc_mod, "require_issue_inventory", lambda _s: None)
    monkeypatch.setattr(override_misc_mod, "state_path", lambda _args: None)
    monkeypatch.setattr(override_misc_mod, "_plan_file_for_state", lambda _p: None)
    monkeypatch.setattr(
        override_misc_mod, "resolve_ids_from_patterns",
        lambda _state, _patterns, plan=None: [
            "review::a", "review::b", "unused::src/x.py::X"
        ],
    )
    monkeypatch.setattr(override_misc_mod, "annotate_issue", lambda *_a, **_k: None)
    monkeypatch.setattr(override_misc_mod, "append_log_entry", lambda *_a, **_k: None)
    monkeypatch.setattr(
        override_misc_mod, "plan_state_transaction",
        lambda fn, **_kwargs: fn(state, plan),
    )

    override_misc_mod.cmd_plan_note(
        argparse.Namespace(patterns=["x"], text="I read the fixture")
    )

    assert review_item["detail"]["investigation"] == "I read the fixture"
    assert "investigated_at" in review_item["detail"]
    assert "detail" not in closed_item
    assert "detail" not in plain_item
    assert "Set note on 3 issue(s)." in capsys.readouterr().out


def test_plan_note_reports_no_match_without_writing(monkeypatch, capsys) -> None:
    transactions: list[str] = []
    monkeypatch.setattr(
        override_misc_mod, "command_runtime",
        lambda _args: SimpleNamespace(state={"scan_source": "scan"}),
    )
    monkeypatch.setattr(override_misc_mod, "require_issue_inventory", lambda _s: None)
    monkeypatch.setattr(override_misc_mod, "state_path", lambda _args: None)
    monkeypatch.setattr(override_misc_mod, "_plan_file_for_state", lambda _p: None)
    monkeypatch.setattr(override_misc_mod, "load_plan", lambda _p: {})
    monkeypatch.setattr(
        override_misc_mod, "resolve_ids_from_patterns", lambda *_a, **_k: [],
    )
    monkeypatch.setattr(
        override_misc_mod,
        "plan_state_transaction",
        lambda fn, **_kwargs: transactions.append("transact"),
    )

    with pytest.raises(UsageError) as excinfo:
        override_misc_mod.cmd_plan_note(
            argparse.Namespace(patterns=["nope"], text="x")
        )

    assert excinfo.value.exit_code == EXIT_USAGE
    assert "Nothing was annotated" in excinfo.value.message
    assert transactions == []


def test_plan_note_zero_match_leaves_state_and_plan_byte_identical(
    tmp_path, monkeypatch, capsys
) -> None:
    """A refused ``plan note`` must not touch disk at all.

    ``mutate_state_and_plan`` saves both documents unconditionally, so a
    post-transaction refusal stamped ``plan["updated"]`` and rotated
    ``plan.json.bak``. The refusal now happens before the transaction; this
    pins the byte-identity of both files and the absence of a ``.bak``.
    """
    state_file = tmp_path / "state.json"
    plan_file = state_file
    state = state_mod.empty_state()
    state["last_scan"] = "2026-03-01T00:00:00+00:00"
    state["scan_count"] = 3
    state_mod.save_state(state, state_file)
    save_plan({"queue_order": [], "clusters": {}}, plan_file, rotate_backup=False)

    state_before = state_file.read_bytes()
    plan_before = plan_file.read_bytes()

    runtime = SimpleNamespace(state=copy.deepcopy(state), state_path=state_file)
    monkeypatch.setattr(override_misc_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(override_misc_mod, "require_issue_inventory", lambda _s: None)
    monkeypatch.setattr(
        override_misc_mod, "resolve_ids_from_patterns", lambda *_a, **_k: []
    )

    with pytest.raises(UsageError) as excinfo:
        override_misc_mod.cmd_plan_note(
            argparse.Namespace(
                patterns=["no-such-issue"],
                text="x",
                state=state_file,
                lang="python",
                path=".",
            )
        )

    assert excinfo.value.exit_code == EXIT_USAGE
    assert capsys.readouterr().out == ""
    assert state_file.read_bytes() == state_before
    assert plan_file.read_bytes() == plan_before
    assert not plan_file.with_suffix(".json.bak").exists()
    assert not state_file.with_suffix(".json.bak").exists()


def test_plan_note_race_zero_match_refuses_without_writing(
    tmp_path, monkeypatch, capsys
) -> None:
    """The pre-check passes, but the locked read finds nothing (a concurrent
    drain between the two reads). The in-transaction re-resolve must refuse,
    and ``mutate_state_and_plan`` must not have written either document.
    """
    state_file = tmp_path / "state.json"
    plan_file = state_file
    state = state_mod.empty_state()
    state["last_scan"] = "2026-03-01T00:00:00+00:00"
    state["scan_count"] = 3
    state_mod.save_state(state, state_file)
    save_plan(
        {"queue_order": ["review::a"], "clusters": {}}, plan_file, rotate_backup=False
    )

    state_before = state_file.read_bytes()
    plan_before = plan_file.read_bytes()

    runtime = SimpleNamespace(state=copy.deepcopy(state), state_path=state_file)
    monkeypatch.setattr(override_misc_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(override_misc_mod, "require_issue_inventory", lambda _s: None)
    resolved = iter([["review::a"], []])
    monkeypatch.setattr(
        override_misc_mod,
        "resolve_ids_from_patterns",
        lambda *_a, **_k: next(resolved),
    )

    with pytest.raises(UsageError) as excinfo:
        override_misc_mod.cmd_plan_note(
            argparse.Namespace(
                patterns=["review::a"],
                text="x",
                state=state_file,
                lang="python",
                path=".",
            )
        )

    assert excinfo.value.exit_code == EXIT_USAGE
    assert capsys.readouterr().out == ""
    assert state_file.read_bytes() == state_before
    assert plan_file.read_bytes() == plan_before
    assert not plan_file.with_suffix(".json.bak").exists()


def test_cmd_plan_reopen_zero_match_raises_usage_error(monkeypatch, capsys) -> None:
    """A zero-match reopen is a usage refusal (rc 2), not a stdout line + 0."""
    monkeypatch.setattr(override_misc_mod, "state_path", lambda _args: "state.json")
    monkeypatch.setattr(
        override_misc_mod, "load_state", lambda _path: {"work_items": {}}
    )
    monkeypatch.setattr(
        override_misc_mod, "_plan_file_for_state", lambda _path: "plan.json"
    )
    monkeypatch.setattr(
        override_misc_mod, "resolve_issues", lambda *_a, **_k: []
    )
    transactions: list[str] = []
    monkeypatch.setattr(
        override_misc_mod,
        "plan_state_transaction",
        lambda fn, **_kwargs: transactions.append("transact"),
    )

    with pytest.raises(UsageError) as excinfo:
        override_misc_mod.cmd_plan_reopen(argparse.Namespace(patterns=["nope"]))

    assert excinfo.value.exit_code == EXIT_USAGE
    assert "No resolved issues matching" in excinfo.value.message
    assert capsys.readouterr().out == ""
    assert transactions == []


def test_cmd_plan_reopen_race_zero_match_refuses_inside_transaction(
    monkeypatch, capsys
) -> None:
    """The pre-check passes, but the locked read finds nothing (a concurrent
    reopen drained it). The in-transaction guard must refuse before any
    artifact is cleared or a ``Reopened 0`` line is printed."""
    state_data = {"work_items": {}}
    plan: dict = {"queue_order": []}
    cleared: list[str] = []
    logged: list[str] = []

    monkeypatch.setattr(
        override_misc_mod, "state_path", lambda _args: "state.json"
    )
    monkeypatch.setattr(
        override_misc_mod, "load_state", lambda _path: state_data
    )
    monkeypatch.setattr(
        override_misc_mod, "_plan_file_for_state", lambda _path: "plan.json"
    )
    resolved = iter([["review::a"], []])
    monkeypatch.setattr(
        override_misc_mod,
        "resolve_issues",
        lambda *_a, **_k: next(resolved),
    )
    monkeypatch.setattr(
        override_misc_mod,
        "require_protected_review_issue_ids",
        lambda _plan: set(),
    )
    monkeypatch.setattr(
        override_misc_mod,
        "clear_protected_triage_artifacts",
        lambda *_a, **_k: cleared.append("cleared"),
    )
    monkeypatch.setattr(
        override_misc_mod,
        "append_log_entry",
        lambda *_a, **_k: logged.append("logged"),
    )

    def _transaction(fn, **_kwargs):
        return fn(state_data, plan)

    monkeypatch.setattr(override_misc_mod, "plan_state_transaction", _transaction)

    with pytest.raises(UsageError) as excinfo:
        override_misc_mod.cmd_plan_reopen(argparse.Namespace(patterns=["review::a"]))

    assert excinfo.value.exit_code == EXIT_USAGE
    assert "No resolved issues matching" in excinfo.value.message
    assert capsys.readouterr().out == ""
    assert cleared == []
    assert logged == []
    assert plan == {"queue_order": []}


def test_override_misc_focus_and_scan_gate_paths(monkeypatch, capsys) -> None:
    plan = {
        "clusters": {"alpha": {}},
        "active_cluster": None,
        "scan_count_at_plan_start": 3,
        "scan_gate_skipped": False,
    }
    monkeypatch.setattr(override_misc_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(override_misc_mod, "append_log_entry", lambda *_a, **_k: None)
    monkeypatch.setattr(override_misc_mod, "save_plan", lambda *_a, **_k: None)
    monkeypatch.setattr(
        override_misc_mod,
        "set_focus",
        lambda p, name: p.update({"active_cluster": name}),
    )
    monkeypatch.setattr(
        override_misc_mod, "clear_focus", lambda p: p.update({"active_cluster": None})
    )

    override_misc_mod.cmd_plan_focus(
        argparse.Namespace(clear=False, cluster_name="alpha")
    )
    out_focus = capsys.readouterr().out
    assert "Focused on: alpha" in out_focus
    assert plan["active_cluster"] == "alpha"

    override_misc_mod.cmd_plan_focus(argparse.Namespace(clear=True, cluster_name=None))
    out_clear = capsys.readouterr().out
    assert "Focus cleared" in out_clear

    monkeypatch.setattr(
        override_misc_mod, "state_path", lambda _args: Path("state.json")
    )
    monkeypatch.setattr(
        override_misc_mod, "load_state", lambda _path: {"scan_count": 3}
    )

    with pytest.raises(PlanGateBlockedError) as blocked:
        override_misc_mod.cmd_plan_scan_gate(argparse.Namespace(skip=False, note=None))
    assert blocked.value.exit_code == 3
    assert "Scan gate: BLOCKED" in blocked.value.message
    assert capsys.readouterr().out == ""

    with pytest.raises(UsageError) as blank_note:
        override_misc_mod.cmd_plan_scan_gate(
            argparse.Namespace(skip=True, note="   ")
        )
    assert blank_note.value.exit_code == 2
    assert "requires --note explaining why" in blank_note.value.message
    assert capsys.readouterr().out == ""

    override_misc_mod.cmd_plan_scan_gate(
        argparse.Namespace(skip=True, note="too short")
    )
    out_short = capsys.readouterr().out
    assert "marked as satisfied" in out_short
    assert plan["scan_gate_skipped"] is True

    long_note = (
        "Skipping scan gate in this direct test because we are verifying "
        "guard behavior and not advancing a real cycle."
    )
    override_misc_mod.cmd_plan_scan_gate(argparse.Namespace(skip=True, note=long_note))
    out_skip = capsys.readouterr().out
    assert "marked as satisfied" in out_skip
    assert plan["scan_gate_skipped"] is True


def test_plan_promote_moves_backlog_items_into_queue(monkeypatch, capsys) -> None:
    plan = {"queue_order": [], "clusters": {}}
    runtime = SimpleNamespace(state={"issues": {"unused::a": {"status": "open"}}})
    moved: list[tuple[list[str], str, str | None]] = []

    monkeypatch.setattr(reorder_handlers_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(
        reorder_handlers_mod, "require_issue_inventory", lambda _state: True
    )
    monkeypatch.setattr(reorder_handlers_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(reorder_handlers_mod, "save_plan", lambda *_a, **_k: None)
    monkeypatch.setattr(
        reorder_handlers_mod, "append_log_entry", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        reorder_handlers_mod,
        "resolve_ids_from_patterns",
        lambda *_a, **_k: ["unused::a"],
    )

    def _move_items(plan_obj, issue_ids, position, target=None, offset=None):
        moved.append((list(issue_ids), position, target))
        plan_obj["queue_order"].extend(issue_ids)
        return len(issue_ids)

    monkeypatch.setattr(reorder_handlers_mod, "move_items", _move_items)

    reorder_handlers_mod.cmd_plan_promote(
        argparse.Namespace(patterns=["unused"], position="top", target=None)
    )
    out = capsys.readouterr().out

    assert "Promoted 1 item(s)" in out
    assert moved == [(["unused::a"], "top", None)]
    assert plan["queue_order"] == ["unused::a"]
    assert plan["promoted_ids"] == ["unused::a"]


def test_plan_promote_filters_resolved_cluster_members(monkeypatch, capsys) -> None:
    plan = {
        "queue_order": [],
        "clusters": {"cluster-a": {"issue_ids": ["fixed::a", "unused::b"]}},
    }
    runtime = SimpleNamespace(
        state={
            "issues": {
                "fixed::a": {"id": "fixed::a", "status": "fixed"},
                "unused::b": {"id": "unused::b", "status": "open"},
            }
        }
    )
    saved: list[dict] = []

    monkeypatch.setattr(reorder_handlers_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(reorder_handlers_mod, "require_issue_inventory", lambda _state: True)
    monkeypatch.setattr(reorder_handlers_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(reorder_handlers_mod, "save_plan", lambda plan_obj: saved.append(plan_obj))
    monkeypatch.setattr(reorder_handlers_mod, "append_log_entry", lambda *_a, **_k: None)

    reorder_handlers_mod.cmd_plan_promote(
        argparse.Namespace(patterns=["cluster-a"], position="top", target=None)
    )
    out = capsys.readouterr().out

    assert "Promoted 1 item(s)" in out
    assert plan["queue_order"] == ["unused::b"]
    assert plan["promoted_ids"] == ["unused::b"]
    assert saved == [plan]


def test_plan_promote_refuses_when_cluster_has_no_actionable_members(monkeypatch) -> None:
    plan = {"queue_order": [], "clusters": {"cluster-a": {"issue_ids": ["fixed::a"]}}}
    runtime = SimpleNamespace(
        state={"issues": {"fixed::a": {"id": "fixed::a", "status": "fixed"}}}
    )
    saved: list[dict] = []

    monkeypatch.setattr(reorder_handlers_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(reorder_handlers_mod, "require_issue_inventory", lambda _state: True)
    monkeypatch.setattr(reorder_handlers_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(reorder_handlers_mod, "save_plan", lambda plan_obj: saved.append(plan_obj))

    with pytest.raises(CommandError) as excinfo:
        reorder_handlers_mod.cmd_plan_promote(
            argparse.Namespace(patterns=["cluster-a"], position="top", target=None)
        )

    assert excinfo.value.exit_code == EXIT_USAGE
    assert "Nothing was promoted" in excinfo.value.message
    assert plan["queue_order"] == []
    assert saved == []

def _stub_reorder_handler(
    monkeypatch,
    *,
    plan: dict,
    state: dict,
    resolved_ids: list[str],
    saved: list[dict],
) -> None:
    """Wire cmd_plan_reorder/promote to an in-memory plan and canned patterns."""
    monkeypatch.setattr(
        reorder_handlers_mod,
        "command_runtime",
        lambda _args: SimpleNamespace(state=state),
    )
    monkeypatch.setattr(
        reorder_handlers_mod, "require_issue_inventory", lambda _state: True
    )
    monkeypatch.setattr(reorder_handlers_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(
        reorder_handlers_mod, "save_plan", lambda plan_obj: saved.append(plan_obj)
    )
    monkeypatch.setattr(
        reorder_handlers_mod, "append_log_entry", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        reorder_handlers_mod,
        "resolve_ids_from_patterns",
        lambda *_a, **_k: resolved_ids,
    )


@pytest.mark.parametrize("position", ["before", "after"])
def test_plan_reorder_refuses_unresolvable_target(
    monkeypatch, capsys, position
) -> None:
    """`plan reorder <pat> before|after -t <bogus>` must refuse — the engine
    resolves an unknown target to index 0/len, silently moving the items to
    top/bottom on a typo."""
    plan = {"queue_order": ["unused::a", "unused::b"], "clusters": {}}
    saved: list[dict] = []
    _stub_reorder_handler(
        monkeypatch,
        plan=plan,
        state={"issues": {"unused::a": {"id": "unused::a", "status": "open"}}},
        resolved_ids=["unused::a"],
        saved=saved,
    )

    with pytest.raises(UsageError) as excinfo:
        reorder_handlers_mod.cmd_plan_reorder(
            argparse.Namespace(
                patterns=["unused"], position=position, target="ghost::id"
            )
        )

    assert excinfo.value.exit_code == EXIT_USAGE
    assert "ghost::id" in excinfo.value.message
    assert "not in the queue" in excinfo.value.message
    assert capsys.readouterr().out == ""
    assert plan["queue_order"] == ["unused::a", "unused::b"]
    assert saved == []


def test_plan_reorder_refuses_target_that_is_being_moved(
    monkeypatch, capsys
) -> None:
    """`reorder a before -t a` names an anchor that is itself being moved —
    it cannot anchor a relative move and must refuse, not move to the top."""
    plan = {"queue_order": ["unused::a", "unused::b"], "clusters": {}}
    saved: list[dict] = []
    _stub_reorder_handler(
        monkeypatch,
        plan=plan,
        state={"issues": {"unused::a": {"id": "unused::a", "status": "open"}}},
        resolved_ids=["unused::a"],
        saved=saved,
    )

    with pytest.raises(UsageError) as excinfo:
        reorder_handlers_mod.cmd_plan_reorder(
            argparse.Namespace(
                patterns=["unused"], position="before", target="unused::a"
            )
        )

    assert excinfo.value.exit_code == EXIT_USAGE
    assert "unused::a" in excinfo.value.message
    assert capsys.readouterr().out == ""
    assert plan["queue_order"] == ["unused::a", "unused::b"]
    assert saved == []


def test_plan_reorder_refuses_cluster_target_without_queued_members(
    monkeypatch, capsys
) -> None:
    """`reorder <pat> before -t <cluster>` where no member is queued is
    unresolvable — refuse naming the cluster, not member_ids[0]."""
    plan = {
        "queue_order": ["unused::a"],
        "clusters": {"my-cluster": {"issue_ids": ["x::1", "x::2"]}},
    }
    saved: list[dict] = []
    _stub_reorder_handler(
        monkeypatch,
        plan=plan,
        state={"issues": {"unused::a": {"id": "unused::a", "status": "open"}}},
        resolved_ids=["unused::a"],
        saved=saved,
    )

    with pytest.raises(UsageError) as excinfo:
        reorder_handlers_mod.cmd_plan_reorder(
            argparse.Namespace(
                patterns=["unused"], position="before", target="my-cluster"
            )
        )

    assert excinfo.value.exit_code == EXIT_USAGE
    assert "my-cluster" in excinfo.value.message
    assert capsys.readouterr().out == ""
    assert plan["queue_order"] == ["unused::a"]
    assert saved == []


def test_plan_promote_refuses_unresolvable_target(monkeypatch, capsys) -> None:
    """`plan promote <pat> before -t <bogus>` hits the same engine fallback."""
    plan = {"queue_order": ["unused::a"], "clusters": {}}
    saved: list[dict] = []
    _stub_reorder_handler(
        monkeypatch,
        plan=plan,
        state={
            "issues": {
                "unused::a": {"id": "unused::a", "status": "open"},
                "unused::c": {"id": "unused::c", "status": "open"},
            }
        },
        resolved_ids=["unused::c"],
        saved=saved,
    )

    with pytest.raises(UsageError) as excinfo:
        reorder_handlers_mod.cmd_plan_promote(
            argparse.Namespace(
                patterns=["unused::c"], position="before", target="ghost::id"
            )
        )

    assert excinfo.value.exit_code == EXIT_USAGE
    assert "ghost::id" in excinfo.value.message
    assert capsys.readouterr().out == ""
    assert plan["queue_order"] == ["unused::a"]
    assert saved == []


def test_plan_reorder_before_real_target_moves_and_saves(
    monkeypatch, capsys
) -> None:
    """Positive path: a real queued target still moves before it, exit 0."""
    plan = {"queue_order": ["unused::a", "unused::b"], "clusters": {}}
    saved: list[dict] = []
    _stub_reorder_handler(
        monkeypatch,
        plan=plan,
        state={"issues": {"unused::c": {"id": "unused::c", "status": "open"}}},
        resolved_ids=["unused::c"],
        saved=saved,
    )

    reorder_handlers_mod.cmd_plan_reorder(
        argparse.Namespace(
            patterns=["unused::c"], position="before", target="unused::b"
        )
    )

    out = capsys.readouterr().out
    assert "Moved 1 item(s) to before." in out
    assert plan["queue_order"] == ["unused::a", "unused::c", "unused::b"]
    assert saved == [plan]


def test_plan_reorder_top_without_target_succeeds(monkeypatch, capsys) -> None:
    """Positive path: `reorder <pat> top` with no -t keeps working."""
    plan = {"queue_order": ["a::1", "b::1"], "clusters": {}}
    saved: list[dict] = []
    _stub_reorder_handler(
        monkeypatch,
        plan=plan,
        state={"issues": {"b::1": {"id": "b::1", "status": "open"}}},
        resolved_ids=["b::1"],
        saved=saved,
    )

    reorder_handlers_mod.cmd_plan_reorder(
        argparse.Namespace(patterns=["b"], position="top", target=None)
    )

    out = capsys.readouterr().out
    assert "Moved 1 item(s) to top." in out
    assert plan["queue_order"] == ["b::1", "a::1"]
    assert saved == [plan]

def test_plan_reorder_up_with_offset_moves_end_to_end(
    monkeypatch, capsys
) -> None:
    """`reorder <pat> up -t 1` parses the -t offset to int and shifts the
    item one slot — the advertised `plan reorder <pat> up -t 3` path."""
    plan = {"queue_order": ["a::1", "b::1", "c::1"], "clusters": {}}
    saved: list[dict] = []
    _stub_reorder_handler(
        monkeypatch,
        plan=plan,
        state={"issues": {"c::1": {"id": "c::1", "status": "open"}}},
        resolved_ids=["c::1"],
        saved=saved,
    )

    reorder_handlers_mod.cmd_plan_reorder(
        argparse.Namespace(patterns=["c"], position="up", target="1")
    )

    out = capsys.readouterr().out
    assert "Moved 1 item(s) to up." in out
    assert plan["queue_order"] == ["a::1", "c::1", "b::1"]
    assert saved == [plan]


def test_override_skip_helpers_and_commands(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        override_skip_mod, "skip_kind_requires_attestation", lambda _kind: True
    )
    monkeypatch.setattr(
        override_skip_mod,
        "validate_attestation",
        lambda _att, **_kwargs: False,
    )
    assert (
        override_skip_mod._validate_skip_requirements(
            kind="permanent",
            attestation=None,
            note="x",
        )
        is False
    )

    monkeypatch.setattr(override_skip_mod, "skip_kind_state_status", lambda _kind: None)
    assert (
        override_skip_mod._apply_state_skip_resolution(
            kind="temporary",
            state={},
            issue_ids=["i1"],
            note=None,
            attestation=None,
        )
        is None
    )
    monkeypatch.setattr(
        override_skip_mod, "skip_kind_requires_attestation", lambda _kind: False
    )

    runtime = SimpleNamespace(
        state={"last_scan": "2026-03-01T00:00:00+00:00", "scan_count": 2, "issues": {}},
        state_path=None,
    )
    monkeypatch.setattr(override_skip_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(
        override_skip_mod, "require_issue_inventory", lambda _state: True
    )
    monkeypatch.setattr(
        override_skip_mod, "load_plan", lambda _plan_file=None: {"queue_order": []}
    )
    monkeypatch.setattr(
        override_skip_mod,
        "resolve_ids_from_patterns",
        lambda *_a, **_k: [f"i{n}" for n in range(6)],
    )
    with pytest.raises(CommandError):
        override_skip_mod.cmd_plan_skip(
            argparse.Namespace(
                patterns=["review::*"],
                reason=None,
                review_after=None,
                permanent=False,
                false_positive=False,
                note=None,
                attest=None,
                confirm=False,
            )
        )

    plan = {"queue_order": ["i1"], "skipped": {"i1": {"kind": "temporary"}}}
    monkeypatch.setattr(override_skip_mod, "load_plan", lambda _plan_file=None: plan)
    monkeypatch.setattr(
        override_skip_mod,
        "resolve_ids_from_patterns",
        lambda *_a, **_k: ["i1"],
    )
    monkeypatch.setattr(
        override_skip_mod,
        "unskip_items",
        lambda *_a, **_k: (1, ["i1"], []),
    )
    monkeypatch.setattr(
        override_skip_mod.state_mod,
        "resolve_issue_ids",
        lambda _state, issue_ids, _status: issue_ids,
    )
    monkeypatch.setattr(override_skip_mod, "append_log_entry", lambda *_a, **_k: None)
    fresh_state = {"issues": {"i1": {"status": "wontfix"}}}
    monkeypatch.setattr(
        override_skip_mod,
        "plan_state_transaction",
        lambda fn, **_kwargs: fn(fresh_state, plan),
    )

    override_skip_mod.cmd_plan_unskip(argparse.Namespace(patterns=["i1"], force=False))
    out = capsys.readouterr().out
    assert "Unskipped 1 item(s)" in out

def test_cmd_plan_unskip_no_match_raises_usage_error(monkeypatch, capsys) -> None:
    """A pattern resolving to nothing is a usage refusal (exit 2): a typo
    must not read exactly like a successful unskip."""
    runtime = SimpleNamespace(state={"issues": {}}, state_path=None)
    monkeypatch.setattr(override_skip_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(
        override_skip_mod, "require_issue_inventory", lambda _state: True
    )
    monkeypatch.setattr(
        override_skip_mod, "load_plan", lambda _plan_file=None: {"queue_order": []}
    )
    monkeypatch.setattr(
        override_skip_mod, "resolve_ids_from_patterns", lambda *_a, **_k: []
    )
    applied: list[object] = []
    monkeypatch.setattr(
        override_skip_mod,
        "unskip_items",
        lambda *a, **k: applied.append(a) or (0, [], []),
    )

    with pytest.raises(CommandError, match="No matching issues found") as excinfo:
        override_skip_mod.cmd_plan_unskip(
            argparse.Namespace(patterns=["nomatch::*"], force=False)
        )

    assert excinfo.value.exit_code == EXIT_USAGE
    assert capsys.readouterr().out == ""
    assert applied == []


def test_cmd_plan_skip_reconciles_with_fresh_state_after_invalidation(
    monkeypatch,
) -> None:
    runtime_state = {
        "scan_count": 2,
        "issues": {},
        "subjective_integrity": {"target_score": 90.0},
    }
    fresh_state = {
        "scan_count": 2,
        "issues": {},
        "subjective_integrity": {"target_score": 91.0},
    }
    runtime = SimpleNamespace(
        state=runtime_state,
        state_path=None,
        config={"target_strict_score": 55},
    )
    plan = {"queue_order": ["i1"]}
    seen: list[tuple[str, object]] = []

    monkeypatch.setattr(override_skip_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(
        override_skip_mod, "require_issue_inventory", lambda _state: True
    )
    monkeypatch.setattr(override_skip_mod, "load_plan", lambda _plan_file=None: plan)
    monkeypatch.setattr(
        override_skip_mod, "resolve_ids_from_patterns", lambda *_a, **_k: ["i1"]
    )
    monkeypatch.setattr(
        override_skip_mod, "_apply_state_skip_resolution", lambda **_k: None
    )
    monkeypatch.setattr(override_skip_mod, "skip_items", lambda *_a, **_k: 1)
    monkeypatch.setattr(override_skip_mod, "append_log_entry", lambda *_a, **_k: None)
    monkeypatch.setattr(
        override_skip_mod, "invalidate_postflight_scan", lambda *_a, **_k: True
    )
    monkeypatch.setattr(
        override_skip_mod,
        "target_strict_for_state",
        lambda state, config=None: seen.append(("target", state, config)) or 91.0,
    )
    monkeypatch.setattr(
        override_skip_mod,
        "reconcile_plan",
        lambda _plan, _state, *, target_strict: seen.append(
            ("reconcile", _state, target_strict)
        )
        or type(
            "Result",
            (),
            {"lifecycle_phase_changed": True, "lifecycle_phase": "execute"},
        )(),
    )
    monkeypatch.setattr(
        override_skip_mod,
        "plan_state_transaction",
        lambda fn, **_kwargs: fn(fresh_state, plan),
    )
    monkeypatch.setattr(override_skip_mod, "print_agent_guidance", lambda _msg: None)

    override_skip_mod.cmd_plan_skip(
        argparse.Namespace(
            patterns=["i1"],
            reason=None,
            review_after=None,
            permanent=False,
            false_positive=False,
            note=None,
            attest=None,
            confirm=False,
        )
    )

    assert ("target", fresh_state, {"target_strict_score": 55}) in seen
    assert ("reconcile", fresh_state, 91.0) in seen


def test_cmd_plan_skip_print_names_when_resurfacing_is_checked(
    monkeypatch, capsys
) -> None:
    """The confirmation line carries the boundary clause, like help/error."""
    runtime = SimpleNamespace(
        state={"scan_count": 2, "issues": {}}, state_path=None
    )
    fresh_state = {"scan_count": 2, "issues": {}}
    plan = {"queue_order": ["i1"]}

    monkeypatch.setattr(override_skip_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(
        override_skip_mod, "require_issue_inventory", lambda _state: True
    )
    monkeypatch.setattr(override_skip_mod, "load_plan", lambda _plan_file=None: plan)
    monkeypatch.setattr(
        override_skip_mod, "resolve_ids_from_patterns", lambda *_a, **_k: ["i1"]
    )
    monkeypatch.setattr(
        override_skip_mod, "_apply_state_skip_resolution", lambda **_k: None
    )
    monkeypatch.setattr(override_skip_mod, "skip_items", lambda *_a, **_k: 1)
    monkeypatch.setattr(override_skip_mod, "append_log_entry", lambda *_a, **_k: None)
    monkeypatch.setattr(
        override_skip_mod, "invalidate_postflight_scan", lambda *_a, **_k: False
    )
    monkeypatch.setattr(
        override_skip_mod,
        "plan_state_transaction",
        lambda fn, **_kwargs: fn(fresh_state, plan),
    )
    monkeypatch.setattr(override_skip_mod, "print_agent_guidance", lambda _msg: None)

    override_skip_mod.cmd_plan_skip(
        argparse.Namespace(
            patterns=["i1"],
            reason=None,
            review_after=3,
            permanent=False,
            false_positive=False,
            note=None,
            attest=None,
            confirm=False,
        )
    )

    out = capsys.readouterr().out
    assert "Marked to re-surface at scan reconciliation" in out
    assert "review after 3" in out
    assert "only boundary scans advance" in out


def test_cmd_plan_skip_stamps_the_folded_lifecycle_count(monkeypatch) -> None:
    runtime = SimpleNamespace(
        state={"scan_count": 5, "issues": {}}, state_path=None
    )
    fresh_state = {
        "scan_metadata": {
            "python": {
                "scan_count": 5,
                "deferred_scans_since_boundary": 2,
            }
        },
        "issues": {},
    }
    plan = {"queue_order": ["i1"]}
    stamps: list[object] = []

    monkeypatch.setattr(override_skip_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(
        override_skip_mod, "require_issue_inventory", lambda _state: True
    )
    monkeypatch.setattr(override_skip_mod, "load_plan", lambda _plan_file=None: plan)
    monkeypatch.setattr(
        override_skip_mod, "resolve_ids_from_patterns", lambda *_a, **_k: ["i1"]
    )
    monkeypatch.setattr(
        override_skip_mod, "_apply_state_skip_resolution", lambda **_k: None
    )
    monkeypatch.setattr(
        override_skip_mod,
        "skip_items",
        lambda *_a, **kwargs: stamps.append(kwargs.get("scan_count")) or 1,
    )
    monkeypatch.setattr(override_skip_mod, "append_log_entry", lambda *_a, **_k: None)
    monkeypatch.setattr(
        override_skip_mod, "invalidate_postflight_scan", lambda *_a, **_k: False
    )
    monkeypatch.setattr(
        override_skip_mod,
        "plan_state_transaction",
        lambda fn, **_kwargs: fn(fresh_state, plan),
    )
    monkeypatch.setattr(override_skip_mod, "print_agent_guidance", lambda _msg: None)

    override_skip_mod.cmd_plan_skip(
        argparse.Namespace(
            patterns=["i1"],
            reason=None,
            review_after=3,
            permanent=False,
            false_positive=False,
            note=None,
            attest=None,
            confirm=False,
        )
    )

    assert stamps == [3]


def test_cmd_plan_unskip_reconciles_with_reopened_state(monkeypatch) -> None:
    runtime_state = {"issues": {}, "subjective_integrity": {"target_score": 90.0}}
    fresh_state = {
        "issues": {"i1": {"status": "wontfix"}},
        "subjective_integrity": {"target_score": 92.0},
    }
    runtime = SimpleNamespace(
        state=runtime_state,
        state_path=None,
        config={"target_strict_score": 55},
    )
    plan = {"queue_order": ["i1"], "skipped": {"i1": {"kind": "temporary"}}}
    seen: list[tuple[str, object]] = []

    monkeypatch.setattr(override_skip_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(
        override_skip_mod, "require_issue_inventory", lambda _state: True
    )
    monkeypatch.setattr(override_skip_mod, "load_plan", lambda _plan_file=None: plan)
    monkeypatch.setattr(
        override_skip_mod, "resolve_ids_from_patterns", lambda *_a, **_k: ["i1"]
    )
    monkeypatch.setattr(
        override_skip_mod, "unskip_items", lambda *_a, **_k: (1, ["i1"], [])
    )
    monkeypatch.setattr(override_skip_mod, "append_log_entry", lambda *_a, **_k: None)
    monkeypatch.setattr(
        override_skip_mod.state_mod,
        "resolve_issue_ids",
        lambda _state, issue_ids, _status: issue_ids,
    )
    monkeypatch.setattr(
        override_skip_mod, "invalidate_postflight_scan", lambda *_a, **_k: True
    )
    monkeypatch.setattr(
        override_skip_mod,
        "target_strict_for_state",
        lambda state, config=None: seen.append(("target", state, config)) or 92.0,
    )
    monkeypatch.setattr(
        override_skip_mod,
        "reconcile_plan",
        lambda _plan, _state, *, target_strict: seen.append(
            ("reconcile", _state, target_strict)
        )
        or type(
            "Result",
            (),
            {"lifecycle_phase_changed": True, "lifecycle_phase": "execute"},
        )(),
    )
    monkeypatch.setattr(
        override_skip_mod,
        "plan_state_transaction",
        lambda fn, **_kwargs: fn(fresh_state, plan),
    )

    override_skip_mod.cmd_plan_unskip(argparse.Namespace(patterns=["i1"], force=False))

    assert ("target", fresh_state, {"target_strict_score": 55}) in seen
    assert ("reconcile", fresh_state, 92.0) in seen


def test_cmd_plan_backlog_reconciles_after_invalidation(monkeypatch) -> None:
    runtime_state = {"issues": {}, "subjective_integrity": {"target_score": 90.0}}
    runtime = SimpleNamespace(
        state=runtime_state,
        state_path=None,
        config={"target_strict_score": 55},
    )
    state_data = {
        "work_items": {"i1": {"status": "deferred"}},
        "subjective_integrity": {"target_score": 93.0},
    }
    plan = {"queue_order": ["i1"], "skipped": {"i1": {"kind": "temporary"}}}
    seen: list[tuple[str, object]] = []

    monkeypatch.setattr(override_skip_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(
        override_skip_mod, "require_issue_inventory", lambda _state: True
    )
    monkeypatch.setattr(override_skip_mod, "load_plan", lambda _plan_file=None: plan)
    monkeypatch.setattr(
        override_skip_mod, "resolve_ids_from_patterns", lambda *_a, **_k: ["i1"]
    )
    monkeypatch.setattr(override_skip_mod, "backlog_items", lambda *_a, **_k: ["i1"])
    monkeypatch.setattr(
        override_skip_mod.state_mod,
        "resolve_issue_ids",
        lambda _state, issue_ids, _status: issue_ids,
    )
    monkeypatch.setattr(override_skip_mod, "append_log_entry", lambda *_a, **_k: None)
    monkeypatch.setattr(
        override_skip_mod, "invalidate_postflight_scan", lambda *_a, **_k: True
    )
    monkeypatch.setattr(
        override_skip_mod,
        "target_strict_for_state",
        lambda state, config=None: seen.append(("target", state, config)) or 93.0,
    )
    monkeypatch.setattr(
        override_skip_mod,
        "reconcile_plan",
        lambda _plan, _state, *, target_strict: seen.append(
            ("reconcile", _state, target_strict)
        )
        or type(
            "Result",
            (),
            {"lifecycle_phase_changed": True, "lifecycle_phase": "execute"},
        )(),
    )
    monkeypatch.setattr(
        override_skip_mod,
        "plan_state_transaction",
        lambda fn, **_kwargs: fn(state_data, plan),
    )

    override_skip_mod.cmd_plan_backlog(argparse.Namespace(patterns=["i1"]))

    assert ("target", state_data, {"target_strict_score": 55}) in seen
    assert ("reconcile", state_data, 93.0) in seen


def test_cmd_plan_reopen_reconciles_after_invalidation(monkeypatch) -> None:
    state_data = {"subjective_integrity": {"target_score": 94.0}}
    plan = {"queue_order": [], "skipped": {}}
    seen: list[tuple[str, object]] = []

    monkeypatch.setattr(
        override_misc_mod, "state_path", lambda _args: Path("state.json")
    )
    monkeypatch.setattr(override_misc_mod, "load_state", lambda _path: state_data)
    monkeypatch.setattr(
        override_misc_mod, "_plan_file_for_state", lambda _path: Path("state.plan.json")
    )
    monkeypatch.setattr(override_misc_mod, "load_plan", lambda _path=None: plan)
    monkeypatch.setattr(
        override_misc_mod, "resolve_issues", lambda _state, _pattern, _status: ["i1"]
    )
    monkeypatch.setattr(
        override_misc_mod, "purge_uncommitted_ids", lambda *_a, **_k: None
    )
    monkeypatch.setattr(override_misc_mod, "append_log_entry", lambda *_a, **_k: None)
    monkeypatch.setattr(
        override_misc_mod, "invalidate_postflight_scan", lambda *_a, **_k: True
    )
    monkeypatch.setattr(
        override_misc_mod,
        "target_strict_for_state",
        lambda state, config=None: seen.append(("target", state, config)) or 94.0,
    )
    monkeypatch.setattr(
        override_misc_mod,
        "reconcile_plan",
        lambda _plan, _state, *, target_strict: seen.append(
            ("reconcile", _state, target_strict)
        )
        or type(
            "Result",
            (),
            {"lifecycle_phase_changed": True, "lifecycle_phase": "execute"},
        )(),
    )
    monkeypatch.setattr(
        override_misc_mod,
        "plan_state_transaction",
        lambda fn, **_kwargs: fn(state_data, plan),
    )

    override_misc_mod.cmd_plan_reopen(argparse.Namespace(patterns=["i1"]))

    assert ("target", state_data, {}) in seen
    assert ("reconcile", state_data, 94.0) in seen


def test_cmd_plan_reopen_keeps_protected_review_hold_out_of_queue(monkeypatch) -> None:
    state_data = {
        "config": {},
        "work_items": {"held": {"id": "held", "status": "fixed", "detector": "review"}},
    }
    plan = {
        "queue_order": [],
        "skipped": {},
        "epic_triage_meta": {"protected_review_issue_ids": ["held"]},
    }

    monkeypatch.setattr(
        override_misc_mod, "state_path", lambda _args: Path("state.json")
    )
    monkeypatch.setattr(override_misc_mod, "load_state", lambda _path: state_data)
    monkeypatch.setattr(
        override_misc_mod, "_plan_file_for_state", lambda _path: Path("plan.json")
    )
    monkeypatch.setattr(override_misc_mod, "load_plan", lambda _path=None: plan)
    monkeypatch.setattr(
        override_misc_mod,
        "resolve_issues",
        lambda state, _pattern, _status: state["work_items"]["held"].update(status="open") or ["held"],
    )
    monkeypatch.setattr(
        override_misc_mod, "purge_uncommitted_ids", lambda *_a, **_k: None
    )
    monkeypatch.setattr(override_misc_mod, "append_log_entry", lambda *_a, **_k: None)
    monkeypatch.setattr(
        override_misc_mod,
        "plan_state_transaction",
        lambda fn, **_kwargs: fn(state_data, plan),
    )

    override_misc_mod.cmd_plan_reopen(argparse.Namespace(patterns=["held"]))

    assert state_data["work_items"]["held"]["status"] == "open"
    assert plan["queue_order"] == []


def test_cmd_plan_skip_invalid_permanent_skip_exits_nonzero(monkeypatch) -> None:
    runtime = SimpleNamespace(
        state={"last_scan": "2026-03-01T00:00:00+00:00", "scan_count": 2, "issues": {}},
        state_path=None,
    )
    monkeypatch.setattr(override_skip_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(
        override_skip_mod, "require_issue_inventory", lambda _state: True
    )

    with pytest.raises(CommandError) as excinfo:
        override_skip_mod.cmd_plan_skip(
            argparse.Namespace(
                patterns=["review::foo::deadbeef"],
                reason=None,
                review_after=None,
                permanent=True,
                false_positive=False,
                note="Reviewed as intentional architecture debt with a concrete justification.",
                attest=None,
                confirm=False,
            )
        )

    assert excinfo.value.exit_code == 2


def test_validate_skip_requirements_requires_substantive_attestation() -> None:
    """A substantive attestation satisfies a permanent skip; blank/short/placeholders refuse.

    The old magic-phrase gate ('not gaming' + 'reviewed'/'i have
    actually') was echoable theater -- the error message taught the
    exact words. Substantive validation (>= 10 chars, not a placeholder)
    replaces it.
    """
    assert override_skip_mod._validate_skip_requirements(
        kind="permanent",
        attestation="Reviewed against the code; detector is wrong here.",
        note="Reviewed and intentionally accepted for now.",
    )
    assert not override_skip_mod._validate_skip_requirements(
        kind="permanent",
        attestation=None,
        note="Reviewed and intentionally accepted for now.",
    )
    assert not override_skip_mod._validate_skip_requirements(
        kind="false_positive",
        attestation="   ",
        note=None,
    )
    assert not override_skip_mod._validate_skip_requirements(
        kind="permanent",
        attestation="<reason>",
        note="Reviewed and intentionally accepted for now.",
    )


@pytest.mark.parametrize("inventory_key", ["work_items", "issues"])
@pytest.mark.parametrize("kind", ["temporary", "permanent", "false_positive"])
def test_plan_skip_cluster_preserves_resolved_history(monkeypatch, inventory_key, kind):
    import amussis.app.commands.helpers.patterns as patterns_mod
    inventory = {
        key: {"id": key, "status": status, "detector": "unused", "file": "src/example.cpp", "summary": key}
        for key, status in [("fixed-item", "fixed"), ("auto-item", "auto_resolved"),
                            ("open-item", "open"), ("deferred-item", "deferred")]
    }
    state = {inventory_key: inventory, "scan_count": 2}
    members = [*inventory, "synthetic-plan-item"]
    plan = {"queue_order": members[:], "clusters": {"mixed-cluster": {"issue_ids": members[:]}}}
    monkeypatch.setattr(override_skip_mod, "command_runtime", lambda _: SimpleNamespace(state=state, state_path=None))
    monkeypatch.setattr(override_skip_mod, "require_issue_inventory", lambda _: True)
    monkeypatch.setattr(override_skip_mod, "load_plan", lambda _path=None: plan)
    monkeypatch.setattr(patterns_mod, "_collect_queue_ids", lambda *_: set(members))
    monkeypatch.setattr(override_skip_mod, "_validate_temporary_skip_confirmation", lambda **_: True)
    monkeypatch.setattr(override_skip_mod, "_validate_skip_requirements", lambda **_: True)
    calls = []
    monkeypatch.setattr(override_skip_mod, "_apply_state_skip_resolution",
                        lambda **kwargs: calls.append(("state", kwargs["issue_ids"])))
    def skip(_plan, ids, **_kwargs):
        calls.append(("plan", ids))
        return len(ids)
    monkeypatch.setattr(override_skip_mod, "skip_items", skip)
    monkeypatch.setattr(override_skip_mod, "append_log_entry", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(override_skip_mod, "invalidate_postflight_scan", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(
        override_skip_mod,
        "_save_skip_plan_state",
        lambda *, mutate, **_kwargs: mutate(state, plan),
    )
    override_skip_mod.cmd_plan_skip(argparse.Namespace(
        patterns=["mixed-cluster"], reason="reviewed", confirm=True,
        # --review-after is temporary-only (refused for durable kinds), so
        # the durable parametrizations exercise the same plumbing without it.
        review_after=1 if kind == "temporary" else None,
        permanent=kind == "permanent", false_positive=kind == "false_positive",
        note="reviewed", attest="I have actually reviewed these and am not gaming the score"))
    expected = ["open-item", "deferred-item", "synthetic-plan-item"]
    assert calls == [("state", expected), ("plan", expected)]
    assert inventory["fixed-item"]["status"] == "fixed"
    assert inventory["auto-item"]["status"] == "auto_resolved"
