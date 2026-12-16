"""End-to-end transactional JSON contract for ``plan resolve``.

The command mutates state before writing the best-effort query artifact, so a
query write failure must never turn a committed resolution into a failure or
an empty document. Refusals stay atomic and expose their gate and remedy as
data on stdout while keeping the human remedy on stderr.
"""

from __future__ import annotations

from pathlib import Path

from amussis.engine._plan.schema import empty_plan
from amussis.engine.contracts.issues import make_issue
from amussis.engine.plan_state import plan_path_for_state, save_plan
from amussis.state_io import empty_state, load_state, save_state
from amussis.tests._cli_harness import (
    loads_single_json,
    run_cli,
    state_file,
)

_NOTE = "Reviewed the finding against the source and verified the fix."
_ATTEST = "I have actually reviewed this finding and I am not gaming the score."


def _write_project(root: Path, *, work_items: dict[str, dict], plan: dict) -> Path:
    state_path = state_file(root)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state = empty_state()
    state["scan_count"] = 3
    state["last_scan"] = "2026-03-01T00:00:00+00:00"
    state["work_items"].update(work_items)
    save_state(state, state_path)
    save_plan(plan, state_path, rotate_backup=False)
    return state_path


def test_resolve_json_reports_committed_outcome_when_query_path_is_directory(
    tmp_path: Path, monkeypatch
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.chdir(root)
    monkeypatch.setenv("AMUSSIS_ROOT", str(root))
    issue = make_issue(
        "unused",
        "src/example.py",
        "sample",
        tier=1,
        confidence="high",
        summary="sample",
    )
    issue_id = issue["id"]
    plan = empty_plan()
    plan["queue_order"] = [issue_id]
    state_path = _write_project(root, work_items={issue_id: issue}, plan=plan)
    query_path = root / ".amussis" / "query.json"
    query_path.mkdir()

    result = run_cli(
        tmp_path,
        root,
        "--lang",
        "python",
        "plan",
        "resolve",
        issue_id,
        "--note",
        _NOTE,
        "--attest",
        _ATTEST,
        "--json",
    )

    assert result.returncode == 0, result.stdout + result.stderr
    payload = loads_single_json(result.stdout)
    assert payload == {
        "resolved": [issue_id],
        "count": 1,
        "gate": None,
        "next": "amussis scan",
    }
    assert query_path.is_dir()
    assert (
        "query artifact was not written" in result.stderr
        or "Could not write query.json" in result.stderr
    )
    assert load_state(state_path)["work_items"][issue_id]["status"] == "fixed"


def test_resolve_json_refusal_exposes_gate_and_remedy_atomically(
    tmp_path: Path, monkeypatch
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.chdir(root)
    monkeypatch.setenv("AMUSSIS_ROOT", str(root))
    first = make_issue(
        "unused",
        "src/example.py",
        "first",
        tier=1,
        confidence="high",
        summary="first",
    )
    second = make_issue(
        "unused",
        "src/example.py",
        "second",
        tier=1,
        confidence="high",
        summary="second",
    )
    plan = empty_plan()
    plan["queue_order"] = [first["id"], second["id"]]
    state_path = _write_project(
        root,
        work_items={first["id"]: first, second["id"]: second},
        plan=plan,
    )
    plan_path = plan_path_for_state(state_path)
    state_before = state_path.read_bytes()
    plan_before = plan_path.read_bytes()

    result = run_cli(
        tmp_path,
        root,
        "--lang",
        "python",
        "plan",
        "resolve",
        second["id"],
        "--note",
        _NOTE,
        "--attest",
        _ATTEST,
        "--json",
    )

    assert result.returncode == 3, result.stdout + result.stderr
    payload = loads_single_json(result.stdout)
    error = payload["error"]
    assert error["code"] == "blocked"
    assert error["exit_code"] == 3
    details = error["details"]
    assert details["gate"] == "queue_order"
    remedy = details["remedy"]
    assert isinstance(remedy, str) and remedy.strip()
    assert "Queue order violation" in remedy
    assert "amussis plan reorder" in remedy
    assert remedy in result.stderr
    assert result.stdout.count('"error"') == 1
    assert state_path.read_bytes() == state_before
    assert plan_path.read_bytes() == plan_before
