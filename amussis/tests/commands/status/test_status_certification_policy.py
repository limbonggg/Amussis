"""Status policy validation order and terminal evaluation passthrough."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

import amussis.app.commands.status.cmd as status_cmd_mod
from amussis.base.config import ConfigView
from amussis.base.exception_sets import UsageError
from amussis.engine._state.merge import MergeScanOptions, merge_scan
from amussis.engine.contracts.issues import make_issue
from amussis.state_io import empty_state


def _clean_state() -> dict[str, Any]:
    state = empty_state()
    merge_scan(
        state,
        [],
        MergeScanOptions(
            lang="python",
            scan_path=".",
            potentials={"unused": 10},
            declared_detectors=frozenset({"unused"}),
        ),
    )
    return state


def _open_item_state() -> dict[str, Any]:
    state = _clean_state()
    issue = make_issue(
        "review",
        "src/a.py",
        "open-item",
        tier=3,
        confidence="high",
        summary="open review item",
    )
    state["work_items"] = {issue["id"]: issue}
    state["issues"] = state["work_items"]
    return state


def test_status_invalid_policy_is_usage_error_before_scan_gate(
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = SimpleNamespace(
        policy="bogus",
        json=True,
        format="json",
        by_language=False,
        state=None,
    )
    with pytest.raises(UsageError) as exc_info:
        status_cmd_mod.cmd_status(args)
    assert exc_info.value.exit_code == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"]["code"] == "usage"
    assert payload["error"]["exit_code"] == 2


def test_status_terminal_passes_policy_override_evaluation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _clean_state()
    runtime = SimpleNamespace(
        state=state,
        settings=ConfigView.from_mapping({}),
        config={},
    )
    monkeypatch.setattr(status_cmd_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(status_cmd_mod, "load_plan", lambda: {})
    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        status_cmd_mod,
        "render_terminal_status",
        lambda _args, **kwargs: captured.update(kwargs),
    )
    args = SimpleNamespace(
        policy="mechanical-only",
        json=False,
        format="terminal",
        by_language=False,
        state=None,
        lang=None,
        cluster=None,
        scope=None,
    )
    status_cmd_mod._cmd_status(args)
    evaluation = captured["evaluation"]
    assert evaluation.policy == "mechanical-only"
    assert captured["strict_target"] == evaluation.strict_target
    assert captured["certification"] == evaluation.certification
    assert evaluation.strict_target["met"] is True
    assert evaluation.strict_target["policy"] == "mechanical-only"


def test_status_reports_queue_blocker_only_under_certified_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _open_item_state()
    issue_id = next(iter(state["work_items"]))
    runtime = SimpleNamespace(
        state=state,
        settings=ConfigView.from_mapping({}),
        config={},
    )
    monkeypatch.setattr(status_cmd_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(status_cmd_mod, "load_plan", lambda: {})
    captured: dict[str, Any] = {}
    monkeypatch.setattr(
        status_cmd_mod,
        "render_terminal_status",
        lambda _args, **kwargs: captured.update(kwargs),
    )

    def _run(policy: str) -> Any:
        args = SimpleNamespace(
            policy=policy,
            json=False,
            format="terminal",
            by_language=False,
            state=None,
            lang=None,
            cluster=None,
            scope=None,
        )
        status_cmd_mod._cmd_status(args)
        return captured["evaluation"]

    mechanical = _run("mechanical-only")
    assert mechanical.strict_target["met"] is True
    assert mechanical.certification["blockers"] == []

    certified = _run("certified")
    assert certified.strict_target["met"] is False
    assert certified.certification["certified"] is False
    codes = [
        blocker["code"] for blocker in certified.strict_target["blockers"]
    ]
    assert "queue_not_drained" in codes
    assert [blocker["code"] for blocker in certified.certification["blockers"]] == codes
    blocker = next(
        item
        for item in certified.strict_target["blockers"]
        if item["code"] == "queue_not_drained"
    )
    assert blocker["details"]["count"] == 1
    assert blocker["details"]["sample_ids"] == [issue_id]
