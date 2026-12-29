"""Tests for CLI helper utilities and smoke baseline parsing."""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

from amussis.app.commands.helpers.query import (
    load_query_result,
    write_query,
)
from amussis.base.config import (
    coerce_target_score,
    target_strict_score_from_config,
)
from amussis.cli import _apply_persisted_exclusions, create_parser
from amussis.cli import main as cli_main
from amussis.engine.contracts.state_reads import scan_count_total, scan_path_of
from amussis.state_score_snapshot import (
    incomplete_scope_qualification,
    measured_score_snapshot,
)

_SMOKE_PROJECT = Path(__file__).resolve().parents[1] / "fixtures" / "cli_smoke_project"


class TestTargetScoreHelpers:
    def test_coerce_target_score_handles_invalid_inputs(self):
        assert coerce_target_score(None) == 85.0
        assert coerce_target_score("  ") == 85.0
        assert coerce_target_score("bad", fallback=97.0) == 97.0
        assert coerce_target_score(True, fallback=96.0) == 96.0

    def test_coerce_target_score_clamps_range(self):
        assert coerce_target_score(-1) == 0.0
        assert coerce_target_score(120) == 100.0
        assert coerce_target_score("99.5") == 99.5

    def test_target_strict_score_from_config_uses_fallbacks(self):
        assert target_strict_score_from_config(None) == 85.0
        assert target_strict_score_from_config({"target_strict_score": None}) == 85.0
        assert target_strict_score_from_config({"target_strict_score": "97"}) == 97.0
        assert target_strict_score_from_config({"target_strict_score": 120}) == 100.0


class TestWriteQuery:
    def test_writes_valid_json(self, tmp_path, monkeypatch):
        query_file = tmp_path / ".amussis" / "query.json"
        monkeypatch.setattr(
            "amussis.app.commands.helpers.query.query_file_path",
            lambda: query_file,
        )

        data = {"results": [1, 2, 3], "count": 3}
        write_query(data)

        assert query_file.exists()
        loaded = json.loads(query_file.read_text())
        assert loaded["results"] == [1, 2, 3]
        assert loaded["count"] == 3

    def test_creates_parent_directory(self, tmp_path, monkeypatch):
        query_file = tmp_path / "deep" / "nested" / "query.json"
        monkeypatch.setattr(
            "amussis.app.commands.helpers.query.query_file_path",
            lambda: query_file,
        )

        write_query({"ok": True})
        assert query_file.exists()

    def test_handles_write_error_gracefully(self, tmp_path, monkeypatch):
        """If the file cannot be written, no exception should escape.

        The failure is injected at the atomic-write seam the core query
        writer looks up, so the outcome is deterministic on every
        platform (a leading-backslash path resolves to the current
        drive's root on Windows and is writable there).
        """
        query_file = tmp_path / ".amussis" / "query.json"
        monkeypatch.setattr(
            "amussis.app.commands.helpers.query.query_file_path",
            lambda: query_file,
        )

        def _denied(_filepath, _content):
            raise PermissionError("injected write failure")

        monkeypatch.setattr(
            "amussis.base.search.query.safe_write_text", _denied
        )

        outcome = write_query({"data": 1})
        assert outcome is not None
        assert outcome.ok is False

    def test_load_query_result_returns_parse_error_contract(self, tmp_path, monkeypatch):
        query_file = tmp_path / ".amussis" / "query.json"
        query_file.parent.mkdir(parents=True, exist_ok=True)
        query_file.write_text("{bad json", encoding="utf-8")
        monkeypatch.setattr(
            "amussis.app.commands.helpers.query.query_file_path",
            lambda: query_file,
        )

        result = load_query_result()
        assert result.ok is False
        assert result.payload is None
        assert result.error_kind == "query_parse_error"
        assert result.message

    def test_load_query_result_success_payload(self, tmp_path, monkeypatch):
        query_file = tmp_path / ".amussis" / "query.json"
        query_file.parent.mkdir(parents=True, exist_ok=True)
        query_file.write_text(json.dumps({"command": "review"}), encoding="utf-8")
        monkeypatch.setattr(
            "amussis.app.commands.helpers.query.query_file_path",
            lambda: query_file,
        )

        result = load_query_result()
        assert result.ok is True
        assert result.error_kind is None
        assert result.payload == {"command": "review"}


class TestApplyPersistedExclusions:
    def test_cli_exclusions_applied(self, monkeypatch):
        captured = []
        monkeypatch.setattr(
            "amussis.cli.set_exclusions", lambda pats: captured.extend(pats)
        )
        args = SimpleNamespace(exclude=["node_modules", "dist"])
        config = {"exclude": []}
        _apply_persisted_exclusions(args, config)
        assert "node_modules" in captured
        assert "dist" in captured

    def test_persisted_exclusions_merged(self, monkeypatch):
        captured = []
        monkeypatch.setattr(
            "amussis.cli.set_exclusions", lambda pats: captured.extend(pats)
        )
        args = SimpleNamespace(exclude=["cli_only"])
        config = {"exclude": ["persisted_one"]}
        _apply_persisted_exclusions(args, config)
        assert "cli_only" in captured
        assert "persisted_one" in captured

    def test_no_duplicates_in_combined(self, monkeypatch):
        captured = []
        monkeypatch.setattr(
            "amussis.cli.set_exclusions", lambda pats: captured.extend(pats)
        )
        args = SimpleNamespace(exclude=["shared"])
        config = {"exclude": ["shared"]}
        _apply_persisted_exclusions(args, config)
        assert captured.count("shared") == 1

    def test_no_exclusions_does_nothing(self, monkeypatch):
        called = []
        monkeypatch.setattr(
            "amussis.cli.set_exclusions", lambda pats: called.append(pats)
        )
        args = SimpleNamespace(exclude=None)
        config = {"exclude": []}
        _apply_persisted_exclusions(args, config)
        assert len(called) == 0

    def test_missing_config_key_handled(self, monkeypatch):
        """Config with no 'exclude' key should not crash."""
        captured = []
        monkeypatch.setattr(
            "amussis.cli.set_exclusions", lambda pats: captured.extend(pats)
        )
        args = SimpleNamespace(exclude=["foo"])
        config = {}
        _apply_persisted_exclusions(args, config)
        assert "foo" in captured


def _run_smoke_scan(tmp_path, monkeypatch, capsys) -> tuple[Path, dict]:
    project = tmp_path / "cli_smoke_project"
    shutil.copytree(_SMOKE_PROJECT, project)
    monkeypatch.chdir(project)
    state_file = project / ".amussis" / "state.json"

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "amussis",
            "scan",
            "--lang",
            "python",
            "--path",
            "src",
            "--state",
            ".amussis/state.json",
            "--skip-slow",
            "--no-badge",
        ],
    )
    cli_main()

    scan_out = capsys.readouterr().out
    # A first-ever narrowed scan does not certify the project: the
    # clean votes abstain and the scores stay unavailable.
    assert "Scores unavailable" in scan_out
    assert "only a scoped scan of src has been measured" in scan_out

    assert state_file.is_file()
    state = json.loads(state_file.read_text(encoding="utf-8"))
    return state_file, state


def _assert_smoke_zero_work_state(state: dict) -> None:
    work_items = state["work_items"]
    assert scan_count_total(state) == 1
    assert scan_path_of(state) == "src"
    assert state["stats"]["total"] == len(work_items)
    # Legitimate zero work, explained rather than bare ``{}``: the
    # fixture is mechanically clean and the default objective
    # profile synthesizes no subjective placeholders, so the scan
    # contract is an empty work set. The scan was narrowed to
    # ``src`` on a first-ever run, so its only potentials are
    # incomplete-scoped headlines: their clean votes abstain from
    # the scoring feed, no dimension rows are measured, and the
    # seeded placeholder tuple stays unprinted and out of the
    # scan history. The executed ``next --format json`` follow-up
    # at the end of this test pins the contract-shaped zero-work
    # document.
    assert work_items == {}
    assert state["stats"]["total"] == 0
    assert not state.get("dimension_scores")
    assert measured_score_snapshot(state) == (None, None, None, None)
    qualification = incomplete_scope_qualification(state)
    assert qualification is not None
    assert "src" in qualification
    history_row = state["scan_history"][-1]
    assert history_row["overall_score"] is None
    assert history_row["objective_score"] is None
    assert history_row["strict_score"] is None
    assert history_row["verified_strict_score"] is None
    assert state["tool_version"]
    for item_id, item in work_items.items():
        assert item["id"] == item_id
        assert item["status"] == "open"
        assert item["detector"]
        assert item["file"]
        assert isinstance(item["tier"], int)


def _assert_smoke_parser_contract(state_file: Path) -> None:
    parser = create_parser()
    state_arg = str(state_file)
    status_args = parser.parse_args(
        ["--lang", "python", "status", "--state", state_arg]
    )
    assert status_args.command == "status"

    review_args = parser.parse_args(
        [
            "--lang",
            "python",
            "review",
            "--prepare",
            "--path",
            "src",
            "--state",
            state_arg,
        ]
    )
    assert review_args.command == "review"
    assert review_args.prepare is True


def _assert_smoke_next_payload(monkeypatch, capsys, state_file: Path) -> None:
    # Execute the follow-up for real (not parser-only): zero work
    # still yields the contract-shaped JSON document, never a bare
    # ``{}``. The queue total mirrors the served items exactly.
    capsys.readouterr()
    monkeypatch.setattr(
        sys,
        "argv",
        ["amussis", "next", "--format", "json", "--state", str(state_file)],
    )
    cli_main()
    captured = capsys.readouterr().out
    payload = json.loads(captured[captured.index("{") :])
    assert payload["command"] == "next"
    assert isinstance(payload["items"], list)
    assert payload["queue"]["total"] == len(payload["items"]) == 0
    assert payload["items"] == []
    assert all(
        isinstance(item.get("id"), str) and item["id"] for item in payload["items"]
    )
    assert all("detector" in item for item in payload["items"])


class TestCliSmokeBaseline:
    def test_smoke_fixture_scan_and_followup_commands(
        self, tmp_path, monkeypatch, capsys
    ):
        """Run a real scan over the checked-in fixture, then parse follow-ups.

        The fixture is the only end-to-end baseline in the suite. Copy it into
        ``tmp_path`` so the scan, its state, and the plan it creates never
        touch this checkout, then assert the state contract the scan exists to
        produce.
        """
        state_file, state = _run_smoke_scan(tmp_path, monkeypatch, capsys)
        _assert_smoke_zero_work_state(state)
        _assert_smoke_parser_contract(state_file)
        _assert_smoke_next_payload(monkeypatch, capsys, state_file)
