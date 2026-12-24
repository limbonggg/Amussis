"""``status --json`` publishes the strict-target blocker count.

The score target alone is a saturated signal; the stop gate is target met
AND no open tier-4/security blockers. Both JSON forms must carry the count
so a consumer never has to re-derive it from the inventory.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import amussis.app.commands.status.cmd as status_cmd_mod
from amussis.base.config import ConfigView
from amussis.state_io import empty_state


def _runtime(state: dict, config: dict | None = None) -> SimpleNamespace:
    raw_config = config or {}
    return SimpleNamespace(
        state=state,
        config=raw_config,
        settings=ConfigView.from_mapping(raw_config),
        state_path=None,
    )


def _item(
    issue_id: str,
    *,
    detector: str,
    tier: int,
    status: str = "open",
    suppressed: bool = False,
    kind: str = "mechanical_defect",
    origin: str = "scan",
) -> dict:
    return {
        "id": issue_id,
        "detector": detector,
        "file": "a.py",
        "tier": tier,
        "status": status,
        "suppressed": suppressed,
        "work_item_kind": kind,
        "origin": origin,
        "confidence": "high",
        "summary": "",
        "detail": {},
        "note": None,
        "first_seen": "2026-01-01T00:00:00+00:00",
        "last_seen": "2026-01-01T00:00:00+00:00",
        "resolved_at": None,
        "reopen_count": 0,
    }


def _state() -> dict:
    state = empty_state()
    state["scan_metadata"] = {
        "source": "scan",
        "python": {
            "scan_count": 1,
            "last_scan": "2026-01-01T00:00:00+00:00",
            "scan_path": ".",
        },
    }
    state["overall_score"] = 90.0
    state["objective_score"] = 90.0
    state["strict_score"] = 90.0
    state["verified_strict_score"] = 90.0
    state["stats"] = {"open": 5, "total": 5}
    state["work_items"] = {
        "security::a.py::sqli": _item(
            "security::a.py::sqli", detector="security", tier=2
        ),
        "smells::a.py::long": _item("smells::a.py::long", detector="smells", tier=4),
        "smells::a.py::style": _item("smells::a.py::style", detector="smells", tier=3),
        "security::a.py::hidden": _item(
            "security::a.py::hidden", detector="security", tier=3, suppressed=True
        ),
        "subjective_review::a.py::assess": _item(
            "subjective_review::a.py::assess",
            detector="subjective_review",
            tier=4,
            kind="assessment_request",
            origin="synthetic_task",
        ),
    }
    return state


def _stub_status_support(monkeypatch, state: dict, config: dict | None = None) -> None:
    runtime = _runtime(state, config)
    monkeypatch.setattr(
        status_cmd_mod, "command_runtime", lambda _args, **_kwargs: runtime
    )
    monkeypatch.setattr(
        status_cmd_mod, "scorecard_dimensions_payload", lambda *_args, **_kwargs: []
    )
    monkeypatch.setattr(status_cmd_mod, "suppression_metrics", lambda _state: {})
    monkeypatch.setattr(status_cmd_mod, "require_issue_inventory", lambda _state: None)


def test_status_json_carries_blocking_open(monkeypatch, capsys) -> None:
    state = _state()
    _stub_status_support(monkeypatch, state, {"target_strict_score": 85})

    status_cmd_mod.cmd_status(SimpleNamespace(json=True))
    payload = json.loads(capsys.readouterr().out)

    strict_target = payload["strict_target"]
    assert strict_target["state"] == "above"
    assert strict_target["blocking_open"] == 2
    assert "2 open blockers" in strict_target["warning"]


def test_status_terminal_renders_blocker_warning(monkeypatch, capsys) -> None:
    """The stop rule must be visible on the terminal surface, not only JSON.

    ``show_strict_target_progress`` had no production caller, so an agent
    reading ``amussis status`` text never saw the blocker warning that
    ``status --json`` carries.
    """
    import amussis.app.commands.status.flow as flow_mod

    state = _state()
    _stub_status_support(monkeypatch, state, {"target_strict_score": 85})
    monkeypatch.setattr(flow_mod, "load_plan", lambda **_kwargs: {})
    monkeypatch.setattr(flow_mod, "write_status_query", lambda _request: None)

    status_cmd_mod.cmd_status(SimpleNamespace(json=False, lang="python", path="."))

    out = capsys.readouterr().out
    assert "2 open blockers remain" in out
    assert "Strict 90.0 (target: 85.0)" in out
    assert "target 85.0 reached!" not in out


def test_status_terminal_without_blockers_keeps_output_unchanged(
    monkeypatch, capsys
) -> None:
    import amussis.app.commands.status.flow as flow_mod

    state = _state()
    for issue in state["work_items"].values():
        if issue["tier"] == 4 or issue["detector"] == "security":
            issue["status"] = "resolved"
    _stub_status_support(monkeypatch, state, {"target_strict_score": 85})
    monkeypatch.setattr(flow_mod, "load_plan", lambda **_kwargs: {})
    monkeypatch.setattr(flow_mod, "write_status_query", lambda _request: None)

    status_cmd_mod.cmd_status(SimpleNamespace(json=False, lang="python", path="."))

    out = capsys.readouterr().out
    assert "blocker" not in out
    assert "Strict target:" not in out


def test_by_language_terminal_renders_blocker_warning(monkeypatch, capsys) -> None:
    state = _state()
    _stub_status_support(monkeypatch, state, {"target_strict_score": 85})
    monkeypatch.setattr(status_cmd_mod, "state_path", lambda _args: Path("state.json"))
    monkeypatch.setattr(status_cmd_mod, "load_state_read_only", lambda _path: state)

    status_cmd_mod.cmd_status(SimpleNamespace(json=False, by_language=True))

    out = capsys.readouterr().out
    assert "2 open blockers remain" in out
    assert "above target" not in out
    assert "on target" not in out


def test_by_language_json_carries_blocking_open(monkeypatch, capsys) -> None:
    state = _state()
    _stub_status_support(monkeypatch, state, {"target_strict_score": 85})
    monkeypatch.setattr(status_cmd_mod, "state_path", lambda _args: Path("state.json"))
    monkeypatch.setattr(status_cmd_mod, "load_state_read_only", lambda _path: state)

    status_cmd_mod.cmd_status(SimpleNamespace(json=True, by_language=True))
    payload = json.loads(capsys.readouterr().out)

    strict_target = payload["strict_target"]
    assert strict_target["state"] == "above"
    assert strict_target["blocking_open"] == 2
    assert "2 open blockers" in strict_target["warning"]
