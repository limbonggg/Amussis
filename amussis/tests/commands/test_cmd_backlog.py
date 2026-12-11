"""Tests for amussis.app.commands.backlog."""

from __future__ import annotations

from types import SimpleNamespace

import amussis.app.commands.backlog.cmd as backlog_mod
from amussis.app.commands.helpers.command_runtime import CommandRuntime


def _args(**overrides):
    base = {
        "count": 1,
        "scope": None,
        "status": "open",
        "group": "item",
        "format": "terminal",
        "explain": False,
        "output": None,
        "lang": None,
        "path": ".",
        "state": None,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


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

    backlog_mod.cmd_backlog(_args())

    assert captured["view"] is backlog_mod.BACKLOG_QUEUE_VIEW
    deps = captured["deps"]
    assert isinstance(deps, backlog_mod.QueueRenderDeps)
    assert deps.build_work_queue_fn is backlog_mod.build_backlog_queue

def test_cmd_backlog_prints_triage_banner_and_state_line_while_pending(
    monkeypatch, capsys
) -> None:
    """Backlog hands out direct resolve commands; while triage is pending it
    must banner the phase instead of teaching queue bypass in silence."""
    from amussis.engine._plan.schema import empty_plan

    plan = empty_plan()
    plan["plan_start_scores"] = {"strict": 72.0}
    plan["epic_triage_meta"] = {"triaged_ids": ["review::old"]}
    issues = {
        "obj::1": {
            "id": "obj::1",
            "status": "open",
            "detector": "complexity",
            "summary": "Objective work still open",
        },
        "review::old": {
            "id": "review::old",
            "status": "open",
            "detector": "review",
            "summary": "Previously triaged review issue",
            "detail": {"dimension": "naming"},
        },
        "review::new": {
            "id": "review::new",
            "status": "open",
            "detector": "review",
            "summary": "New review issue",
            "detail": {"dimension": "naming"},
        },
    }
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

    backlog_mod.cmd_backlog(_args())

    out = capsys.readouterr().out
    assert rendered == [True]
    assert "TRIAGE PENDING" in out
    assert (
        "Phase: execute \u00b7 triage: pending behind objective backlog "
        "(1 new review item) \u2014 amussis plan triage" in out
    )
