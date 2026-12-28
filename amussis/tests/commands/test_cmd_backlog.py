"""Tests for amussis.app.commands.backlog."""

from __future__ import annotations

import amussis.app.commands.backlog.cmd as backlog_mod
from amussis.app.commands.helpers.command_runtime import CommandRuntime
from amussis.tests.commands._command_fixtures import (
    queue_command_args,
    triage_pending_issues,
    triage_pending_plan,
)


def test_cmd_backlog_uses_backlog_queue(monkeypatch) -> None:
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        backlog_mod,
        "command_runtime",
        lambda _args: CommandRuntime(
            config={},
            state={"issues": {}, "dimension_scores": {}, "scan_path": ".", "last_scan": "2026-01-01"},
            state_path="/tmp/fake-state.json",
        ),
    )
    monkeypatch.setattr(backlog_mod, "require_issue_inventory", lambda _state: True)
    monkeypatch.setattr(backlog_mod, "check_config_staleness", lambda _config: None)

    def _build_and_render(*_args, **kwargs):
        captured["view"] = kwargs["view"]
        captured["deps"] = kwargs["deps"]

    monkeypatch.setattr(backlog_mod, "build_and_render_queue", _build_and_render)

    backlog_mod.cmd_backlog(queue_command_args())

    assert captured["view"] is backlog_mod.BACKLOG_QUEUE_VIEW
    deps = captured["deps"]
    assert isinstance(deps, backlog_mod.QueueRenderDeps)
    assert deps.build_work_queue_fn is backlog_mod.build_backlog_queue

def test_cmd_backlog_prints_triage_banner_and_state_line_while_pending(
    monkeypatch, capsys
) -> None:
    """Backlog hands out direct resolve commands; while triage is pending it
    must banner the phase instead of teaching queue bypass in silence."""
    plan = triage_pending_plan()
    issues = triage_pending_issues()
    state = {
        "issues": issues,
        "dimension_scores": {},
        "scan_path": ".",
        "last_scan": "2026-01-01",
    }
    monkeypatch.setattr(
        backlog_mod,
        "command_runtime",
        lambda _args: CommandRuntime(
            config={},
            state=state,
            state_path="/tmp/fake-state.json",
        ),
    )
    monkeypatch.setattr(backlog_mod, "require_issue_inventory", lambda _state: True)
    monkeypatch.setattr(backlog_mod, "check_config_staleness", lambda _config: None)
    monkeypatch.setattr(backlog_mod, "load_plan", lambda: plan)
    rendered: list[bool] = []
    monkeypatch.setattr(
        backlog_mod,
        "build_and_render_queue",
        lambda *_args, **_kwargs: rendered.append(True),
    )

    backlog_mod.cmd_backlog(queue_command_args())

    out = capsys.readouterr().out
    assert rendered == [True]
    assert "TRIAGE PENDING" in out
    assert (
        "Phase: execute \u00b7 triage: pending behind objective backlog "
        "(1 new review item) \u2014 amussis plan triage" in out
    )
