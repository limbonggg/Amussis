"""Transactional outcome contract for ``plan resolve --json``.

The JSON document is built from the inner flow's actual mutation outcome,
never from the best-effort ``.amussis/query.json`` side artifact. Gate
refusals still emit exactly one stdout error document, with stable flat
``details.gate`` / ``details.remedy`` fields and captured gate prose replayed
to stderr.
"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

from amussis import cli
from amussis import state as state_mod
from amussis.engine._plan.schema import empty_plan
from amussis.engine._plan.schema.constants import (
    TRIAGE_STAGE_IDS,
    WORKFLOW_SCORE_CHECKPOINT_ID,
)
from amussis.engine.plan_state import load_plan, save_plan

_NOTE = "Reviewed the finding against the source and verified the fix."
_ATTEST = "I have actually reviewed this finding and I am not gaming the score."
_BYPASS_NOTE = "Skipping stale triage to unblock objective work this cycle."


@pytest.fixture
def invoke(monkeypatch, capsys):
    """Run the real CLI funnel in-process; return ``(exit_code, out, err)``."""

    def _run(root: Path, *argv: str) -> tuple[int, str, str]:
        monkeypatch.chdir(root)
        monkeypatch.setattr(sys, "argv", ["amussis", "--lang", "python", *argv])
        try:
            cli.main()
            code = 0
        except SystemExit as exc:
            code = int(exc.code or 0)
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return _run


def _single_document(text: str) -> dict:
    """Parse *text* as exactly one JSON document and nothing else."""
    stripped = text.lstrip()
    payload, end = json.JSONDecoder().raw_decode(stripped)
    assert stripped[end:].strip() == "", f"trailing stdout bytes: {stripped[end:]!r}"
    assert isinstance(payload, dict)
    return payload


def _issue(detector: str = "unused", name: str = "sample") -> dict:
    return state_mod.make_issue(
        detector,
        "src/example.py",
        name,
        tier=1,
        confidence="high",
        summary=name,
    )


def _write_project(
    root: Path,
    *,
    work_items: dict[str, dict],
    plan: dict,
    scan_count: int = 3,
) -> Path:
    state_dir = root / ".amussis"
    state_dir.mkdir(parents=True, exist_ok=True)
    state = state_mod.empty_state()
    state["scan_count"] = scan_count
    state["last_scan"] = "2026-03-01T00:00:00+00:00"
    state["work_items"].update(work_items)
    state_file = state_dir / "state.json"
    state_mod.save_state(state, state_file)
    save_plan(plan, state_file, rotate_backup=False)
    return state_file


def _assert_blocked(
    code: int,
    out: str,
    err: str,
    *,
    gate: str,
    remedy_contains: tuple[str, ...] = (),
) -> dict:
    assert code == 3, out + err
    payload = _single_document(out)
    error = payload["error"]
    assert error["code"] == "blocked"
    assert error["exit_code"] == 3
    assert error["details"]["gate"] == gate
    remedy = error["details"]["remedy"]
    assert isinstance(remedy, str) and remedy.strip()
    for needle in remedy_contains:
        assert needle in remedy, (needle, remedy)
        assert needle in err, (needle, err)
    assert out.count('"error"') == 1
    return error


def test_resolve_json_query_write_failure_reports_actual_outcome(
    invoke, tmp_path: Path, monkeypatch
) -> None:
    issue = _issue()
    issue_id = issue["id"]
    plan = empty_plan()
    plan["queue_order"] = [issue_id]
    state_file = _write_project(
        tmp_path, work_items={issue_id: issue}, plan=plan
    )
    query_dir = tmp_path / ".amussis" / "query.json"
    query_dir.mkdir()

    code, out, err = invoke(
        tmp_path,
        "plan",
        "resolve",
        issue_id,
        "--note",
        _NOTE,
        "--attest",
        _ATTEST,
        "--json",
    )

    assert code == 0, out + err
    payload = _single_document(out)
    assert payload == {
        "resolved": [issue_id],
        "count": 1,
        "gate": None,
        "next": "amussis scan",
    }
    assert "query artifact was not written" in err or "Could not write query.json" in err
    assert state_mod.load_state(state_file)["work_items"][issue_id]["status"] == "fixed"


def test_resolve_json_mixed_batch_reports_expanded_synthetic_and_real_ids(
    invoke, tmp_path: Path
) -> None:
    issue = _issue()
    issue_id = issue["id"]
    synthetic_id = "workflow::run-scan"
    plan = empty_plan()
    plan["queue_order"] = [synthetic_id, issue_id]
    state_file = _write_project(
        tmp_path, work_items={issue_id: issue}, plan=plan
    )

    code, out, err = invoke(
        tmp_path,
        "plan",
        "resolve",
        synthetic_id,
        issue_id,
        "--note",
        _NOTE,
        "--attest",
        _ATTEST,
        "--json",
    )

    assert code == 0, out + err
    payload = _single_document(out)
    assert payload == {
        "resolved": [synthetic_id, issue_id],
        "count": 2,
        "gate": None,
        "next": "amussis scan",
    }
    assert state_mod.load_state(state_file)["work_items"][issue_id]["status"] == "fixed"
    assert load_plan(state_file)["queue_order"] == []


def test_resolve_json_mixed_glob_batch_reports_deduped_expanded_and_real_ids(
    invoke, tmp_path: Path
) -> None:
    issue = _issue()
    issue_id = issue["id"]
    plan = empty_plan()
    plan["queue_order"] = [
        "workflow::communicate-score",
        "workflow::import-scores",
        issue_id,
    ]
    state_file = _write_project(
        tmp_path, work_items={issue_id: issue}, plan=plan
    )

    code, out, err = invoke(
        tmp_path,
        "plan",
        "resolve",
        "workflow::*",
        "workflow::communicate-score",
        issue_id,
        "--note",
        _NOTE,
        "--attest",
        _ATTEST,
        "--json",
    )

    assert code == 0, out + err
    payload = _single_document(out)
    assert payload == {
        "resolved": [
            "workflow::communicate-score",
            "workflow::import-scores",
            issue_id,
        ],
        "count": 3,
        "gate": None,
        "next": "amussis scan",
    }
    assert state_mod.load_state(state_file)["work_items"][issue_id]["status"] == "fixed"


def test_resolve_json_workflow_glob_reports_expanded_ids(
    invoke, tmp_path: Path
) -> None:
    issue = _issue()
    issue_id = issue["id"]
    plan = empty_plan()
    plan["queue_order"] = [
        "workflow::communicate-score",
        "workflow::import-scores",
        issue_id,
    ]
    state_file = _write_project(
        tmp_path, work_items={issue_id: issue}, plan=plan
    )

    code, out, err = invoke(
        tmp_path,
        "plan",
        "resolve",
        "workflow::*",
        "--json",
    )

    assert code == 0, out + err
    payload = _single_document(out)
    assert payload == {
        "resolved": ["workflow::communicate-score", "workflow::import-scores"],
        "count": 2,
        "gate": None,
        "next": "amussis next",
    }
    assert state_mod.load_state(state_file)["work_items"][issue_id]["status"] == "open"


def test_resolve_json_queue_order_gate_details_remedy_and_atomicity(
    invoke, tmp_path: Path
) -> None:
    first = _issue(name="first")
    second = _issue(name="second")
    first_id, second_id = first["id"], second["id"]
    plan = empty_plan()
    plan["queue_order"] = [first_id, second_id]
    state_file = _write_project(
        tmp_path,
        work_items={first_id: first, second_id: second},
        plan=plan,
    )
    plan_before = state_file.read_bytes()

    code, out, err = invoke(
        tmp_path,
        "plan",
        "resolve",
        second_id,
        "--note",
        _NOTE,
        "--attest",
        _ATTEST,
        "--json",
    )

    _assert_blocked(
        code,
        out,
        err,
        gate="queue_order",
        remedy_contains=("Queue order violation", "amussis plan reorder"),
    )
    assert state_mod.load_state(state_file)["work_items"][second_id]["status"] == "open"
    assert state_file.read_bytes() == plan_before


def test_resolve_json_empty_cluster_gate_details_remedy_and_atomicity(
    invoke, tmp_path: Path
) -> None:
    issue = _issue()
    issue_id = issue["id"]
    plan = empty_plan()
    plan["queue_order"] = [issue_id]
    plan["clusters"] = {"empty-cluster": {"issue_ids": []}}
    state_file = _write_project(
        tmp_path, work_items={issue_id: issue}, plan=plan
    )
    plan_before = state_file.read_bytes()

    code, out, err = invoke(
        tmp_path,
        "plan",
        "resolve",
        "empty-cluster",
        "--note",
        _NOTE,
        "--attest",
        _ATTEST,
        "--json",
    )

    _assert_blocked(
        code,
        out,
        err,
        gate="cluster",
        remedy_contains=("empty-cluster", "amussis plan cluster add"),
    )
    assert state_mod.load_state(state_file)["work_items"][issue_id]["status"] == "open"
    assert state_file.read_bytes() == plan_before


def test_resolve_json_workflow_triage_gate_details_and_remedy(
    invoke, tmp_path: Path
) -> None:
    plan = empty_plan()
    plan["queue_order"] = [WORKFLOW_SCORE_CHECKPOINT_ID]
    plan["epic_triage_meta"] = {"triage_stages": {}}
    state_file = _write_project(tmp_path, work_items={}, plan=plan)

    code, out, err = invoke(
        tmp_path,
        "plan",
        "resolve",
        WORKFLOW_SCORE_CHECKPOINT_ID,
        "--json",
    )

    _assert_blocked(
        code,
        out,
        err,
        gate="triage",
        remedy_contains=("triage not complete", "amussis plan triage"),
    )
    # A blocked workflow gate injects the triage stages into the plan by
    # design; the workflow item itself is still unresolved.
    assert WORKFLOW_SCORE_CHECKPOINT_ID in load_plan(state_file)["queue_order"]


def test_resolve_json_workflow_scan_gate_details_and_remedy(
    invoke, tmp_path: Path
) -> None:
    plan = empty_plan()
    plan["queue_order"] = [WORKFLOW_SCORE_CHECKPOINT_ID]
    plan["epic_triage_meta"] = {
        "triage_stages": {},
        "last_completed_at": "2026-01-01T00:00:00+00:00",
    }
    plan["scan_count_at_plan_start"] = 5
    state_file = _write_project(
        tmp_path, work_items={}, plan=plan, scan_count=5
    )

    code, out, err = invoke(
        tmp_path,
        "plan",
        "resolve",
        WORKFLOW_SCORE_CHECKPOINT_ID,
        "--json",
    )

    _assert_blocked(
        code,
        out,
        err,
        gate="scan",
        remedy_contains=("no scan has run this cycle", "amussis scan"),
    )
    assert load_plan(state_file)["queue_order"] == [WORKFLOW_SCORE_CHECKPOINT_ID]


def test_resolve_json_triage_dependency_gate_details_and_remedy(
    invoke, tmp_path: Path
) -> None:
    plan = empty_plan()
    plan["queue_order"] = list(TRIAGE_STAGE_IDS)
    plan["epic_triage_meta"] = {"triage_stages": {}}
    state_file = _write_project(tmp_path, work_items={}, plan=plan)

    code, out, err = invoke(
        tmp_path,
        "plan",
        "resolve",
        "triage::reflect",
        "--json",
    )

    _assert_blocked(
        code,
        out,
        err,
        gate="triage_dependency",
        remedy_contains=("blocked by: observe",),
    )
    assert load_plan(state_file)["queue_order"] == list(TRIAGE_STAGE_IDS)


def test_resolve_json_protected_review_gate_details_and_remedy(
    invoke, tmp_path: Path
) -> None:
    issue = _issue(detector="review", name="held-review")
    issue_id = issue["id"]
    plan = empty_plan()
    plan["queue_order"] = [issue_id]
    plan["epic_triage_meta"] = {"protected_review_issue_ids": [issue_id]}
    state_file = _write_project(
        tmp_path, work_items={issue_id: issue}, plan=plan
    )
    before = state_file.read_bytes()

    code, out, err = invoke(
        tmp_path,
        "plan",
        "resolve",
        issue_id,
        "--note",
        _NOTE,
        "--attest",
        _ATTEST,
        "--json",
    )

    error = _assert_blocked(code, out, err, gate="protected_review")
    assert issue_id in error["message"]
    assert issue_id in error["details"]["remedy"]
    assert issue_id in err
    assert state_file.read_bytes() == before


def test_resolve_json_triage_guardrail_gate_keeps_detailed_message(
    invoke, tmp_path: Path
) -> None:
    issue = _issue(detector="review", name="new-review")
    issue_id = issue["id"]
    plan = empty_plan()
    plan["queue_order"] = [issue_id]
    plan["epic_triage_meta"] = {}
    state_file = _write_project(
        tmp_path, work_items={issue_id: issue}, plan=plan
    )
    before = state_file.read_bytes()

    code, out, err = invoke(
        tmp_path,
        "plan",
        "resolve",
        issue_id,
        "--note",
        _NOTE,
        "--attest",
        _ATTEST,
        "--json",
    )

    error = _assert_blocked(
        code,
        out,
        err,
        gate="triage",
        remedy_contains=("not been triaged", "amussis plan triage"),
    )
    assert "BLOCKED:" in error["message"]
    assert "not been triaged" in error["message"]
    assert state_file.read_bytes() == before


def test_resolve_json_mixed_batch_cluster_preflight_captures_stderr_remedy(
    invoke, tmp_path: Path
) -> None:
    issue = _issue()
    issue_id = issue["id"]
    synthetic_id = "workflow::run-scan"
    plan = empty_plan()
    plan["queue_order"] = [synthetic_id, issue_id]
    plan["clusters"] = {"empty-cluster": {"issue_ids": []}}
    state_file = _write_project(
        tmp_path, work_items={issue_id: issue}, plan=plan
    )
    before = state_file.read_bytes()

    code, out, err = invoke(
        tmp_path,
        "plan",
        "resolve",
        synthetic_id,
        "empty-cluster",
        "--note",
        _NOTE,
        "--attest",
        _ATTEST,
        "--json",
    )

    _assert_blocked(
        code,
        out,
        err,
        gate="cluster",
        remedy_contains=("empty-cluster", "amussis plan cluster add"),
    )
    assert state_mod.load_state(state_file)["work_items"][issue_id]["status"] == "open"
    assert state_file.read_bytes() == before


def test_resolve_json_success_reports_bypassed_triage_gate(
    invoke, tmp_path: Path
) -> None:
    issue = _issue(detector="review", name="bypassed-review")
    issue_id = issue["id"]
    plan = empty_plan()
    plan["queue_order"] = [issue_id]
    plan["epic_triage_meta"] = {}
    state_file = _write_project(
        tmp_path, work_items={issue_id: issue}, plan=plan
    )

    code, out, err = invoke(
        tmp_path,
        "plan",
        "resolve",
        issue_id,
        "--force-resolve",
        "--note",
        _BYPASS_NOTE,
        "--confirm",
        "--json",
    )

    assert code == 0, out + err
    payload = _single_document(out)
    assert payload == {
        "resolved": [issue_id],
        "count": 1,
        "gate": {"status": "bypassed", "gates": ["triage"]},
        "next": "amussis scan",
    }
    assert state_mod.load_state(state_file)["work_items"][issue_id]["status"] == "fixed"


def test_resolve_json_workflow_force_bypass_reports_applied_gates(
    invoke, tmp_path: Path
) -> None:
    issue = _issue()
    issue_id = issue["id"]
    plan = empty_plan()
    plan["queue_order"] = [WORKFLOW_SCORE_CHECKPOINT_ID, issue_id]
    plan["epic_triage_meta"] = {"triage_stages": {}}
    plan["scan_count_at_plan_start"] = 5
    state_file = _write_project(
        tmp_path, work_items={issue_id: issue}, plan=plan, scan_count=5
    )

    code, out, err = invoke(
        tmp_path,
        "plan",
        "resolve",
        WORKFLOW_SCORE_CHECKPOINT_ID,
        "--force-resolve",
        "--note",
        _BYPASS_NOTE,
        "--json",
    )

    assert code == 0, out + err
    payload = _single_document(out)
    assert payload == {
        "resolved": [WORKFLOW_SCORE_CHECKPOINT_ID],
        "count": 1,
        "gate": {"status": "bypassed", "gates": ["triage", "scan"]},
        "next": "amussis next",
    }
    assert state_mod.load_state(state_file)["work_items"][issue_id]["status"] == "open"


def test_resolve_json_force_resolve_without_applied_gate_keeps_gate_null(
    invoke, tmp_path: Path
) -> None:
    issue = _issue()
    issue_id = issue["id"]
    plan = empty_plan()
    plan["queue_order"] = [issue_id]
    plan["epic_triage_meta"] = {}
    state_file = _write_project(
        tmp_path, work_items={issue_id: issue}, plan=plan
    )

    code, out, err = invoke(
        tmp_path,
        "plan",
        "resolve",
        issue_id,
        "--force-resolve",
        "--note",
        _BYPASS_NOTE,
        "--confirm",
        "--json",
    )

    assert code == 0, out + err
    payload = _single_document(out)
    assert payload["resolved"] == [issue_id]
    assert payload["gate"] is None
    assert state_mod.load_state(state_file)["work_items"][issue_id]["status"] == "fixed"


def test_resolve_json_mixed_batch_queue_order_gate_is_atomic(
    invoke, tmp_path: Path
) -> None:
    first = _issue(name="first")
    second = _issue(name="second")
    synthetic_id = "workflow::run-scan"
    plan = empty_plan()
    plan["queue_order"] = [synthetic_id, first["id"], second["id"]]
    state_file = _write_project(
        tmp_path,
        work_items={first["id"]: first, second["id"]: second},
        plan=plan,
    )
    before = state_file.read_bytes()

    code, out, err = invoke(
        tmp_path,
        "plan",
        "resolve",
        synthetic_id,
        second["id"],
        "--note",
        _NOTE,
        "--attest",
        _ATTEST,
        "--json",
    )

    _assert_blocked(
        code,
        out,
        err,
        gate="queue_order",
        remedy_contains=("Queue order violation", "amussis plan reorder"),
    )
    assert "Resolved:" not in err
    assert load_plan(state_file)["queue_order"] == [
        synthetic_id,
        first["id"],
        second["id"],
    ]
    assert state_file.read_bytes() == before


def test_resolve_json_mixed_batch_triage_gate_is_atomic(
    invoke, tmp_path: Path
) -> None:
    issue = _issue(detector="review", name="new-review")
    synthetic_id = "workflow::run-scan"
    plan = empty_plan()
    plan["queue_order"] = [synthetic_id, issue["id"]]
    plan["epic_triage_meta"] = {}
    state_file = _write_project(tmp_path, work_items={issue["id"]: issue}, plan=plan)
    before = state_file.read_bytes()

    code, out, err = invoke(
        tmp_path,
        "plan",
        "resolve",
        synthetic_id,
        issue["id"],
        "--note",
        _NOTE,
        "--attest",
        _ATTEST,
        "--json",
    )

    _assert_blocked(
        code,
        out,
        err,
        gate="triage",
        remedy_contains=("not been triaged", "amussis plan triage"),
    )
    assert "Resolved:" not in err
    assert load_plan(state_file)["queue_order"] == [synthetic_id, issue["id"]]
    assert state_file.read_bytes() == before


def test_resolve_json_force_resolve_out_of_order_reports_queue_order_bypass(
    invoke, tmp_path: Path
) -> None:
    first = _issue(name="first")
    second = _issue(name="second")
    plan = empty_plan()
    plan["queue_order"] = [first["id"], second["id"]]
    plan["epic_triage_meta"] = {}
    state_file = _write_project(
        tmp_path,
        work_items={first["id"]: first, second["id"]: second},
        plan=plan,
    )

    code, out, err = invoke(
        tmp_path,
        "plan",
        "resolve",
        second["id"],
        "--force-resolve",
        "--note",
        _BYPASS_NOTE,
        "--confirm",
        "--json",
    )

    assert code == 0, out + err
    payload = _single_document(out)
    assert payload["resolved"] == [second["id"]]
    assert payload["gate"] == {"status": "bypassed", "gates": ["queue_order"]}
    assert state_mod.load_state(state_file)["work_items"][second["id"]]["status"] == "fixed"


def test_resolve_json_remedy_is_the_gates_own_not_earlier_prose(
    invoke, tmp_path: Path
) -> None:
    issue = _issue(detector="review", name="held-review")
    issue_id = issue["id"]
    plan = empty_plan()
    plan["queue_order"] = [*TRIAGE_STAGE_IDS, issue_id]
    plan["epic_triage_meta"] = {
        "triage_stages": {},
        "protected_review_issue_ids": [issue_id],
    }
    state_file = _write_project(tmp_path, work_items={issue_id: issue}, plan=plan)
    before = state_file.read_bytes()

    code, out, err = invoke(
        tmp_path,
        "plan",
        "resolve",
        "triage::reflect",
        issue_id,
        "--force-resolve",
        "--note",
        _BYPASS_NOTE,
        "--confirm",
        "--json",
    )

    error = _assert_blocked(code, out, err, gate="protected_review")
    assert issue_id in error["details"]["remedy"]
    assert "blocked by" not in error["details"]["remedy"]
    assert state_file.read_bytes() == before


def test_resolve_json_cluster_remedy_is_plain_when_stderr_is_a_tty(
    invoke, tmp_path: Path, monkeypatch
) -> None:
    class _Tty(io.StringIO):
        def isatty(self) -> bool:
            return True

    tty = _Tty()
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setattr(sys, "stderr", tty)
    issue = _issue()
    synthetic_id = "workflow::run-scan"
    plan = empty_plan()
    plan["queue_order"] = [synthetic_id, issue["id"]]
    plan["clusters"] = {"empty-cluster": {"issue_ids": []}}
    _write_project(tmp_path, work_items={issue["id"]: issue}, plan=plan)

    code, out, _err = invoke(
        tmp_path,
        "plan",
        "resolve",
        synthetic_id,
        "empty-cluster",
        "--note",
        _NOTE,
        "--attest",
        _ATTEST,
        "--json",
    )

    assert code == 3, out
    error = _single_document(out)["error"]
    assert error["details"]["gate"] == "cluster"
    remedy = error["details"]["remedy"]
    assert "empty-cluster" in remedy
    assert "amussis plan cluster add" in remedy
    assert "\x1b[" not in remedy
    # The terminal copy is colored; only the machine-readable remedy is plain.
    assert "\x1b[" in tty.getvalue()
    assert "empty-cluster" in tty.getvalue()


def test_resolve_json_mixed_batch_reconciled_queue_gate_is_atomic(
    invoke, tmp_path: Path
) -> None:
    issue = _issue()
    synthetic_id = "workflow::run-scan"
    plan = empty_plan()
    plan["queue_order"] = [synthetic_id]
    plan["epic_triage_meta"] = {}
    state_file = _write_project(tmp_path, work_items={issue["id"]: issue}, plan=plan)
    before = state_file.read_bytes()

    code, out, err = invoke(
        tmp_path,
        "plan",
        "resolve",
        synthetic_id,
        issue["id"],
        "--note",
        _NOTE,
        "--attest",
        _ATTEST,
        "--json",
    )

    _assert_blocked(
        code,
        out,
        err,
        gate="queue_order",
        remedy_contains=("Queue order violation",),
    )
    assert "Resolved:" not in err
    assert state_file.read_bytes() == before


def test_resolve_terminal_forced_triage_dependency_still_prints_the_block(
    invoke, tmp_path: Path
) -> None:
    plan = empty_plan()
    plan["queue_order"] = list(TRIAGE_STAGE_IDS)
    plan["epic_triage_meta"] = {"triage_stages": {}}
    _write_project(tmp_path, work_items={}, plan=plan)

    code, out, err = invoke(
        tmp_path,
        "plan",
        "resolve",
        "triage::reflect",
        "--force-resolve",
        "--note",
        _BYPASS_NOTE,
    )

    assert code == 0, out + err
    assert "Cannot resolve triage::reflect — blocked by: observe" in out
    assert "Resolved: triage::reflect" in out


def test_resolve_json_forced_triage_without_note_reports_the_note_requirement(
    invoke, tmp_path: Path
) -> None:
    plan = empty_plan()
    # The forced triage::reflect prints its dependency block first; the remedy
    # must be the refusing gate's own text, not that earlier prose.
    plan["queue_order"] = [*TRIAGE_STAGE_IDS, WORKFLOW_SCORE_CHECKPOINT_ID]
    plan["epic_triage_meta"] = {"triage_stages": {}}
    state_file = _write_project(tmp_path, work_items={}, plan=plan)
    before = state_file.read_bytes()

    code, out, err = invoke(
        tmp_path,
        "plan",
        "resolve",
        "triage::reflect",
        WORKFLOW_SCORE_CHECKPOINT_ID,
        "--force-resolve",
        "--json",
    )

    error = _assert_blocked(code, out, err, gate="triage")
    remedy = error["details"]["remedy"]
    assert "--force-resolve still requires a non-empty --note" in remedy
    assert "blocked by: observe" not in remedy
    assert state_file.read_bytes() == before
