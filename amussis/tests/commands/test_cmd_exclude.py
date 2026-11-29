"""Tests for amussis.app.commands.exclude."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import amussis.app.commands.exclude as exclude_mod
import amussis.app.commands.scan.workflow as workflow
from amussis.app.commands.helpers.command_runtime import CommandRuntime
from amussis.base.exception_sets import UsageError
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.engine._state.filtering import make_issue
from amussis.engine._state.schema import empty_state
from amussis.languages.framework import make_lang_run
from amussis.languages.python import PythonConfig

# A valid attestation: "not gaming" plus one of "i have actually"/"reviewed".
ATTEST = "I have actually reviewed the scope and I am not gaming the score"


def _args(pattern: str, runtime: CommandRuntime, *, attest: str | None = ATTEST):
    return SimpleNamespace(pattern=pattern, attest=attest, runtime=runtime)


@pytest.fixture(autouse=True)
def operator_config(tmp_path, monkeypatch):
    """Keep the operator config inside the test's tmp dir.

    ``exclude`` is operator-scoped: it writes the user-global config, so the
    test must never touch the real one.
    """
    path = tmp_path / "operator.json"
    monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(path))
    return path


def _scanned_state(tmp_path):
    """A project whose state was produced by a real scan merge.

    The contract is about the persisted record set, so the fixture has to be a
    document the scan pipeline really wrote: a hand-shaped ``issues`` map
    carries detector IDs the registry may not know, and normalization then
    drops them.
    """
    root = tmp_path / "root"
    (root / "src").mkdir(parents=True)
    (root / "src" / "owner.py").write_text("def owner():\n    return 1\n")
    state_dir = root / ".amussis"
    state_dir.mkdir(parents=True, exist_ok=True)
    runtime = workflow.ScanRuntime(
        args=SimpleNamespace(force_resolve=False),
        state_path=state_dir / "state-python.json",
        state=empty_state(),
        path=root,
        config={"ignore": [], "needs_rescan": False},
        lang=make_lang_run(PythonConfig()),
        lang_label="",
        profile="full",
        effective_include_slow=True,
        zone_overrides=None,
    )
    issue = make_issue(
        "test_coverage",
        "src/owner.py",
        "untested_module",
        tier=3,
        confidence="high",
        summary="Synthetic owner has no direct mapping",
        detail={"kind": "untested_module", "loc": 40, "loc_weight": 2.0},
    )
    with runtime_scope(RuntimeContext(project_root=root)):
        workflow.merge_scan_results(
            runtime, [issue], {"test_coverage": 10}, {"total_files": 1}
        )
    return root, runtime.state_path


def test_cmd_exclude_marks_config_stale_without_state_changes(
    monkeypatch,
    tmp_path,
    capsys,
):
    state_file = tmp_path / "state-python.json"
    state_file.write_text("{}")

    config: dict = {}
    state = {
        "issues": {},
        "subjective_assessments": {"naming_quality": {"score": 72}},
    }
    runtime = CommandRuntime(config=config, state=state, state_path=state_file)

    monkeypatch.setattr(exclude_mod.config_mod, "save_config", lambda cfg: None)
    save_state_calls: list[tuple[dict, object]] = []
    monkeypatch.setattr(
        exclude_mod.state_mod,
        "save_state",
        lambda st, path: save_state_calls.append((st, path)),
    )

    exclude_mod.cmd_exclude(_args(".claude", runtime))

    # The pattern is operator-scoped: `save_config` drops operator-scoped keys,
    # so the project config never carries it.
    assert "exclude" not in config
    assert config["needs_rescan"] is True
    assert save_state_calls == []
    assert state["subjective_assessments"]["naming_quality"]["score"] == 72

    out = capsys.readouterr().out
    assert "Added exclude pattern: .claude" in out
    assert "Config changed — scores may be stale. Run: amussis scan" in out


def test_cmd_exclude_requires_an_attestation(monkeypatch, tmp_path, capsys):
    """Excluding a path removes scope -- it takes the same gate as `suppress`."""
    state_file = tmp_path / "state-python.json"
    state_file.write_text("{}")

    config: dict = {}
    runtime = CommandRuntime(config=config, state={}, state_path=state_file)

    saved: list[dict] = []
    monkeypatch.setattr(
        exclude_mod.config_mod, "save_config", lambda cfg: saved.append(dict(cfg))
    )

    with pytest.raises(UsageError):
        exclude_mod.cmd_exclude(_args(".claude", runtime, attest=None))

    captured = capsys.readouterr()
    assert saved == []
    assert "exclude" not in config
    assert "requires --attest" in captured.err
    assert "not gaming" in captured.err
    # Nothing was written anywhere: not the project config, not the operator one.
    assert not (tmp_path / "operator.json").exists()


def test_cmd_exclude_writes_the_operator_config_and_discloses_it(
    monkeypatch, tmp_path, capsys
):
    """The operator write is global, so the output has to say so."""
    state_file = tmp_path / "state-python.json"
    state_file.write_text("{}")

    config: dict = {}
    runtime = CommandRuntime(config=config, state={}, state_path=state_file)
    monkeypatch.setattr(exclude_mod.config_mod, "save_config", lambda cfg: None)

    exclude_mod.cmd_exclude(_args(".claude", runtime))

    operator = json.loads((tmp_path / "operator.json").read_text())
    assert operator["exclude"] == [".claude"]

    out = capsys.readouterr().out
    assert str(tmp_path / "operator.json") in out
    assert "ALL projects" in out


def test_cmd_exclude_keeps_the_records_and_the_plan(monkeypatch, tmp_path, capsys):
    """The pattern is a scan-time fact: nothing is deleted before the scan.

    Deleting the matching records shrank the numerator against the scan-time
    denominator, which printed a gain of 2.7 points on every channel that the
    next honest scan took back -- and it destroyed the evidence of what was
    found.
    """
    root, state_file = _scanned_state(tmp_path)
    before = json.loads(state_file.read_text())
    issue_id = next(iter(before["work_items"]))

    # A living plan that still points at the finding. The old code purged it in
    # the same breath as deleting the record; the plan is the queue the operator
    # works from, and a scope change no scan has confirmed yet has no business
    # rewriting it.
    plan_file = state_file.parent / "plan.json"
    plan_file.write_text(
        json.dumps({"queue_order": [issue_id]}, indent=2), encoding="utf-8"
    )
    plan_before = plan_file.read_bytes()

    config: dict = {}
    runtime = CommandRuntime(
        config=config, state=dict(before), state_path=state_file
    )
    monkeypatch.setattr(exclude_mod.config_mod, "save_config", lambda cfg: None)

    exclude_mod.cmd_exclude(_args("src/*", runtime))

    after = json.loads(state_file.read_text())
    assert after["work_items"] == before["work_items"]
    assert plan_file.read_bytes() == plan_before

    out = capsys.readouterr().out
    # The operator is told how many records the pattern covers, not how many
    # were destroyed.
    assert "1 matching open issue(s) drop out of scope on the next scan" in out
    assert "their records stay in the state until then" in out
    assert "Removed" not in out


def test_cmd_exclude_does_not_move_the_published_score(monkeypatch, tmp_path):
    """The score may only move when a scan re-measures it."""
    root, state_file = _scanned_state(tmp_path)
    before = json.loads(state_file.read_text())
    # A fixture that cannot move would make this assertion vacuous.
    assert before["overall_score"] < 100.0

    config: dict = {}
    runtime = CommandRuntime(
        config=config,
        state=json.loads(state_file.read_text()),
        state_path=state_file,
    )
    monkeypatch.setattr(exclude_mod.config_mod, "save_config", lambda cfg: None)

    exclude_mod.cmd_exclude(_args("src/*", runtime))

    after = json.loads(state_file.read_text())
    assert after["overall_score"] == before["overall_score"]
    assert after["strict_score"] == before["strict_score"]
    assert after["work_items"] == before["work_items"]
    assert after["potentials"] == before["potentials"]
    entry = after["attestation_log"][-1]
    assert entry["command"] == "exclude"
    assert entry["pattern"] == "src/*"
    assert entry["affected"] == 1
