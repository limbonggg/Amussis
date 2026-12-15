"""An explicit state file keeps default plan I/O beside that state."""

from __future__ import annotations

import json
import sys

import pytest

import amussis.cli as cli
from amussis.engine._plan.schema import empty_plan
from amussis.engine._state.schema import empty_state


@pytest.fixture
def isolated_states(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    state_file = tmp_path / ".amussis" / "typescript" / "state-typescript.json"
    state_file.parent.mkdir(parents=True)
    issue_id = "security::src/service.ts::scoped"
    state = empty_state()
    state.update(last_scan="2026-10-10T00:00:00+00:00", scan_count=1, scan_path=".")
    state["work_items"][issue_id] = {
        "id": issue_id,
        "detector": "security",
        "file": "src/service.ts",
        "summary": "Scoped TypeScript finding",
        "status": "open",
        "tier": 1,
        "confidence": "high",
        "detail": {},
    }
    scoped_plan = empty_plan()
    scoped_plan["queue_order"] = [issue_id]
    state["plan"] = scoped_plan
    state_file.write_text(json.dumps(state))
    root_plan = empty_plan()
    root_plan["queue_order"] = ["security::src/php.php::foreign"]
    root_plan["skipped"] = {"php-only": {"kind": "temporary"}}
    root_state = tmp_path / ".amussis" / "state.json"
    root = empty_state()
    root["plan"] = root_plan
    root_state.write_text(json.dumps(root))
    return state_file, root_state


@pytest.mark.parametrize("command", [["next"], ["plan", "queue"]])
def test_explicit_state_queue_reads_its_sibling_plan(
    isolated_states,
    command,
    monkeypatch,
    capsys,
):
    state_file, root_state = isolated_states
    before = {path: path.read_bytes() for path in [state_file, root_state]}
    argv = [
        "amussis",
        "--lang",
        "typescript",
        command[0],
        "--state",
        str(state_file),
    ]
    argv.extend(command[1:])
    monkeypatch.setattr(sys, "argv", argv)
    cli.main()
    assert "Scoped TypeScript finding" in capsys.readouterr().out
    assert {path: path.read_bytes() for path in before} == before


def test_explicit_state_plan_reset_writes_only_its_sibling_plan(
    isolated_states,
    monkeypatch,
):
    state_file, root_state = isolated_states
    root_before = root_state.read_bytes()
    state_before = state_file.read_bytes()
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "amussis",
            "--lang",
            "typescript",
            "plan",
            "--state",
            str(state_file),
            "reset",
        ],
    )
    cli.main()
    assert json.loads(state_file.read_text())["plan"]["queue_order"] == []
    assert state_file.with_suffix(".json.bak").read_bytes() == state_before
    assert root_state.read_bytes() == root_before


def test_explicit_state_plan_context_does_not_leak_to_next_invocation(
    isolated_states,
    monkeypatch,
):
    state_file, root_state = isolated_states
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "amussis",
            "--lang",
            "typescript",
            "plan",
            "--state",
            str(state_file),
            "reset",
        ],
    )
    cli.main()
    scoped_before = state_file.read_bytes()
    monkeypatch.setattr(sys, "argv", ["amussis", "plan", "reset"])
    cli.main()
    assert json.loads(root_state.read_text())["plan"]["queue_order"] == []
    assert state_file.read_bytes() == scoped_before
