"""JSON output contract for ``plan queue``.

``plan queue`` renders the same execution population as ``next``/``backlog``.
The additive machine form mirrors them: ``--json``/``--format json`` puts
exactly one JSON document on stdout (the zero-match path included), prose
triage advisories ride stderr, and ``--output FILE`` stays file-only — writing
the JSON document with ``--format json`` and keeping the terminal table when
no JSON format was requested.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from amussis import cli
from amussis.app.cli_support.output_options import normalize_output_options
from amussis.base.exception_sets import EXIT_USAGE
from amussis.engine._plan.persistence import save_plan
from amussis.engine._plan.schema import empty_plan
from amussis.engine._state.schema import empty_state

ISSUE_ID = "review::src/frontend.rs::ownership"


def _write_scanned_project(
    root: Path,
    *,
    empty_cluster: bool = False,
    issue_count: int = 1,
    with_cluster: bool = True,
) -> None:
    """A scanned project with queued review issues and optional clusters."""
    state_dir = root / ".amussis"
    state_dir.mkdir(parents=True, exist_ok=True)
    state = empty_state()
    state["scan_metadata"]["rust"] = {
        "scan_path": ".",
        "last_scan": "2026-01-01T00:00:00+00:00",
        "scan_count": 1,
        "deferred_scans_since_boundary": 0,
        "last_deferred_scan": None,
    }
    issue_ids = [ISSUE_ID]
    for index in range(2, issue_count + 1):
        issue_ids.append(f"review::src/extra{index}.rs::ownership")
    for issue_id in issue_ids:
        file_name = issue_id.rsplit("::", 2)[1]
        state["work_items"][issue_id] = {
            "id": issue_id,
            "status": "open",
            "detector": "review",
            "file": file_name,
            "summary": f"ownership defect in {file_name}",
            "confidence": "high",
            "tier": 3,
            "detail": {"dimension": "design_coherence"},
        }
    (state_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")
    plan = empty_plan()
    plan["queue_order"] = issue_ids
    plan["refresh_state"]["lifecycle_phase"] = "execute"
    if with_cluster:
        plan["clusters"]["alpha"] = {
            "issue_ids": [ISSUE_ID],
            "action_steps": [{"title": "A"}],
            "description": "alpha cluster",
        }
    if empty_cluster:
        plan["clusters"]["empty"] = {"issue_ids": []}
    save_plan(plan, state_dir / "plan.json")


def _run_cli(monkeypatch, root: Path, argv: list[str]) -> int:
    """Run the CLI in-process and return its exit code."""
    monkeypatch.chdir(root)
    monkeypatch.setattr(sys, "argv", ["amussis", "--lang", "rust", *argv])
    try:
        cli.main()
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


def test_plan_queue_parser_accepts_json_spellings_into_one_namespace() -> None:
    """Both spellings normalize onto the field the handler reads."""
    parser = cli.create_parser()

    default = parser.parse_args(["plan", "queue"])
    assert default.format == "terminal"
    assert default.json is False

    for argv in (
        ["plan", "queue", "--json"],
        ["plan", "queue", "--format", "json"],
    ):
        args = parser.parse_args(argv)
        normalize_output_options(args)
        assert args.format == "json"
        assert args.json is True


@pytest.mark.parametrize("flag", [["--json"], ["--format", "json"]])
def test_plan_queue_json_emits_one_document_and_prose_to_stderr(
    monkeypatch, tmp_path, capsys, flag
):
    """stdout is exactly one JSON document; triage prose goes to stderr."""
    _write_scanned_project(tmp_path)

    exit_code = _run_cli(monkeypatch, tmp_path, ["plan", "queue", *flag])
    captured = capsys.readouterr()

    assert exit_code == 0
    payload = json.loads(captured.out)
    assert payload["command"] == "plan queue"
    assert payload["queue"]["mode"] == "execution"
    assert payload["queue"]["total"] == 1
    assert [item["id"] for item in payload["items"]] == [ISSUE_ID]
    assert "Queue:" not in captured.out
    assert "triage" in captured.err.lower()


def test_plan_queue_json_top_slices_items_but_keeps_total(
    monkeypatch, tmp_path, capsys
):
    """``--top`` trims JSON items; ``queue.total`` stays pre-top."""
    _write_scanned_project(tmp_path, issue_count=3, with_cluster=False)

    exit_code = _run_cli(
        monkeypatch,
        tmp_path,
        ["plan", "queue", "--format", "json", "--top", "1"],
    )
    captured = capsys.readouterr()

    assert exit_code == 0
    payload = json.loads(captured.out)
    assert len(payload["items"]) == 1
    assert payload["queue"]["total"] == 3
    assert payload["queue"]["shown_total"] == 1

    exit_code = _run_cli(
        monkeypatch,
        tmp_path,
        ["plan", "queue", "--format", "json", "--top", "0"],
    )
    captured = capsys.readouterr()

    assert exit_code == 0
    payload = json.loads(captured.out)
    assert len(payload["items"]) == 3
    assert payload["queue"]["total"] == 3
    assert "shown_total" not in payload["queue"]


def test_plan_queue_json_zero_match_emits_empty_document_not_prose(
    monkeypatch, tmp_path, capsys
):
    """A filtered-empty queue is still one machine document, never prose."""
    _write_scanned_project(tmp_path, empty_cluster=True)

    exit_code = _run_cli(
        monkeypatch,
        tmp_path,
        ["plan", "queue", "--format", "json", "--cluster", "empty"],
    )
    captured = capsys.readouterr()

    assert exit_code == 0
    payload = json.loads(captured.out)
    assert payload["items"] == []
    assert payload["queue"]["total"] == 0
    assert payload["queue"]["filters"] == {"cluster": "empty"}
    assert "No items match" not in captured.out


@pytest.mark.parametrize("flag", [["--json"], ["--format", "json"]])
def test_plan_queue_json_output_file_is_file_only(
    monkeypatch, tmp_path, capsys, flag
):
    """``--output FILE`` writes the JSON document and leaves stdout empty."""
    _write_scanned_project(tmp_path)
    target = tmp_path / "queue.json"

    exit_code = _run_cli(
        monkeypatch,
        tmp_path,
        ["plan", "queue", *flag, "--output", str(target)],
    )
    captured = capsys.readouterr()

    assert exit_code == 0
    assert captured.out == ""
    assert "written to" in captured.err
    payload = json.loads(target.read_text(encoding="utf-8"))
    assert payload["command"] == "plan queue"
    assert [item["id"] for item in payload["items"]] == [ISSUE_ID]


def test_plan_queue_json_zero_match_still_writes_output_file(
    monkeypatch, tmp_path, capsys
):
    """A zero-match queue writes the empty JSON artifact, not prose or nothing."""
    _write_scanned_project(tmp_path, empty_cluster=True)
    target = tmp_path / "empty.json"

    exit_code = _run_cli(
        monkeypatch,
        tmp_path,
        [
            "plan",
            "queue",
            "--json",
            "--cluster",
            "empty",
            "--output",
            str(target),
        ],
    )
    captured = capsys.readouterr()

    assert exit_code == 0
    assert captured.out == ""
    payload = json.loads(target.read_text(encoding="utf-8"))
    assert payload["items"] == []
    assert payload["queue"]["total"] == 0
    assert payload["queue"]["filters"] == {"cluster": "empty"}


@pytest.mark.parametrize("flag", [["--json"], ["--format", "json"]])
def test_plan_queue_json_refusal_emits_one_error_document(
    monkeypatch, tmp_path, capsys, flag
):
    """A handler refusal is one JSON error document plus prose on stderr."""
    _write_scanned_project(tmp_path)

    exit_code = _run_cli(
        monkeypatch,
        tmp_path,
        ["plan", "queue", *flag, "--cluster", "typo"],
    )
    captured = capsys.readouterr()

    assert exit_code == EXIT_USAGE
    assert json.loads(captured.out) == {
        "error": {
            "code": "usage",
            "exit_code": EXIT_USAGE,
            "message": "Cluster 'typo' does not exist.",
            "details": {},
        }
    }
    assert "Cluster 'typo' does not exist." in captured.err


def test_plan_queue_json_output_refusal_emits_error_document_without_touching_file(
    monkeypatch, tmp_path, capsys
):
    """``--output`` capture must not swallow the refusal document."""
    _write_scanned_project(tmp_path)
    target = tmp_path / "queue.json"
    target.write_text("keep me", encoding="utf-8")

    exit_code = _run_cli(
        monkeypatch,
        tmp_path,
        ["plan", "queue", "--json", "--output", str(target)],
    )
    captured = capsys.readouterr()

    assert exit_code == EXIT_USAGE
    assert target.read_text(encoding="utf-8") == "keep me"
    document = json.loads(captured.out)
    assert document["error"]["code"] == "usage"
    assert "already exists" in document["error"]["message"]
    assert "already exists" in captured.err


@pytest.mark.parametrize("flag", [["--json"], ["--format", "json"]])
def test_plan_queue_json_predispatch_refusal_emits_one_error_document(
    monkeypatch, tmp_path, capsys, flag
):
    """An empty --state is refused before dispatch; the funnel owns the doc."""
    _write_scanned_project(tmp_path)

    exit_code = _run_cli(
        monkeypatch,
        tmp_path,
        ["plan", "--state", "", "queue", *flag],
    )
    captured = capsys.readouterr()

    assert exit_code == EXIT_USAGE
    document = json.loads(captured.out)
    assert document["error"]["code"] == "usage"
    assert document["error"]["exit_code"] == EXIT_USAGE
    assert captured.err


@pytest.mark.parametrize("flag", [["--json"], ["--format", "json"]])
def test_plan_queue_json_empty_output_refusal_emits_one_error_document(
    monkeypatch, tmp_path, capsys, flag
):
    """An empty --output is refused in cmd_plan; queue JSON still gets a doc."""
    _write_scanned_project(tmp_path)

    exit_code = _run_cli(
        monkeypatch,
        tmp_path,
        ["plan", "queue", *flag, "--output", ""],
    )
    captured = capsys.readouterr()

    assert exit_code == EXIT_USAGE
    document = json.loads(captured.out)
    assert document["error"]["code"] == "usage"
    assert "--output" in document["error"]["message"]
    assert captured.err


def test_plan_queue_json_keeps_plan_context_when_only_skipped(
    monkeypatch, tmp_path, capsys
):
    """A plan carrying only skipped entries still feeds the JSON plan block."""
    _write_scanned_project(tmp_path)
    plan = empty_plan()
    plan["queue_order"] = []
    plan["clusters"] = {}
    plan["overrides"] = {}
    plan["skipped"] = {ISSUE_ID: {"kind": "temporary"}}
    plan["refresh_state"]["lifecycle_phase"] = "execute"
    save_plan(plan, tmp_path / ".amussis" / "plan.json")

    exit_code = _run_cli(
        monkeypatch, tmp_path, ["plan", "queue", "--format", "json"]
    )
    captured = capsys.readouterr()

    assert exit_code == 0
    payload = json.loads(captured.out)
    assert payload["plan"]["active"] is True
    assert payload["plan"]["total_skipped"] == 1


def test_plan_queue_explicit_terminal_format_matches_default(
    monkeypatch, tmp_path, capsys
):
    """``--format terminal`` keeps the existing table on stdout."""
    _write_scanned_project(tmp_path)

    exit_code = _run_cli(
        monkeypatch, tmp_path, ["plan", "queue", "--format", "terminal"]
    )
    captured = capsys.readouterr()

    assert exit_code == 0
    assert "Queue: 1 item" in captured.out
    assert "ownership defect in src/frontend.rs" in captured.out
