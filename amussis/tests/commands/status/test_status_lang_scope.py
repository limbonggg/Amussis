"""Explicit ``status --lang`` scopes the dashboard view.

The per-language view already existed behind ``--by-language``; this pins
that an explicit ``--lang`` on the ordinary status path narrows the score
and queue view to that language in both output forms, while an unscoped
status (including one whose language was only inferred from persisted
state) keeps the whole-project dashboard.
"""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest

import amussis.app.commands.status.cmd as status_cmd_mod
import amussis.app.commands.status.flow as flow_mod
from amussis.base.exception_sets import EXIT_USAGE, UsageError
from amussis.base.rounding import display_score_int
from amussis.state_io import empty_state
from amussis.tests.commands._status_test_support import (
    SCAN_TIME,
    make_runtime,
    open_smell_record,
    scan_entry,
)


def _multi_language_state() -> dict:
    state = empty_state()
    state["last_scan"] = SCAN_TIME
    state["scan_count"] = 2
    state["overall_score"] = 80.0
    state["objective_score"] = 80.0
    state["strict_score"] = 70.0
    state["verified_strict_score"] = 70.0
    state["stats"] = {"open": 4, "total": 4}
    state["scan_metadata"] = {
        "source": "scan",
        "python": scan_entry(1),
        "rust": scan_entry(1),
    }
    state["scan_history"] = [
        {"timestamp": SCAN_TIME, "lang": "python", "open": 2},
        {"timestamp": SCAN_TIME, "lang": "rust", "open": 2},
    ]
    state["work_items"] = {
        "smells::a.py::x": open_smell_record("smells::a.py::x", "python", "a.py"),
        "smells::b.py::y": open_smell_record("smells::b.py::y", "python", "b.py"),
        "smells::a.rs::x": open_smell_record("smells::a.rs::x", "rust", "a.rs"),
        "smells::b.rs::y": open_smell_record("smells::b.rs::y", "rust", "b.rs"),
    }
    state["potentials"] = {"python": {"smells": 20}, "rust": {"smells": 200}}
    reduced = {
        "detector": "smells",
        "status": "reduced",
        "confidence": 0.5,
        "reason": "ruff_unavailable",
    }
    state["scan_coverage"] = {
        "python": {
            "status": "reduced",
            "confidence": 0.5,
            "detectors": {"smells": dict(reduced)},
            "warnings": [dict(reduced)],
        }
    }
    state["score_confidence"] = {
        "confidence": 0.5,
        "detectors": [{"detector": "smells", "confidence": 0.5}],
    }
    state["codebase_metrics"] = {
        "python": {"total_files": 10, "total_loc": 100, "total_directories": 2},
        "rust": {"total_files": 5, "total_loc": 50, "total_directories": 1},
    }
    state["scan_completeness"] = {"python": "full", "rust": "partial"}
    return state


def _install_runtime(monkeypatch, state: dict) -> None:
    runtime = make_runtime(state=state, config={"target_strict_score": 85})
    monkeypatch.setattr(
        status_cmd_mod, "command_runtime", lambda _args, **_kwargs: runtime
    )


def _run_json(capsys, *, lang: str | None = None) -> dict:
    args = SimpleNamespace(json=True)
    if lang is not None:
        args.lang = lang
    status_cmd_mod.cmd_status(args)
    return json.loads(capsys.readouterr().out)


def _evidence_only_rust_state() -> dict:
    state = _multi_language_state()
    del state["scan_metadata"]["rust"]
    state["scan_history"] = [
        {"timestamp": "2026-01-02T00:00:00+00:00", "lang": "rust", "open": 2},
        {"timestamp": "2026-01-01T00:00:00+00:00", "lang": "python", "open": 2},
    ]
    state["codebase_metrics"] = {
        "python": {"total_files": 10, "total_loc": 100, "total_directories": 2}
    }
    state["scan_completeness"] = {"python": "full"}
    state["scan_coverage"] = {}
    return state


def _run_by_language_json(monkeypatch, capsys, state: dict) -> dict:
    monkeypatch.setattr(
        status_cmd_mod, "load_state_read_only", lambda _path: state
    )
    status_cmd_mod.cmd_status(SimpleNamespace(json=True, by_language=True))
    return json.loads(capsys.readouterr().out)


def test_explicit_lang_scopes_json_view_and_keeps_envelope(
    monkeypatch, capsys
) -> None:
    state = _multi_language_state()
    original = copy.deepcopy(state)
    _install_runtime(monkeypatch, state)

    unscoped = _run_json(capsys)
    python_doc = _run_json(capsys, lang="python")
    rust_doc = _run_json(capsys, lang="rust")

    assert state == original
    assert set(python_doc) == set(rust_doc) == set(unscoped)

    # The ordinary form remains the whole-project document.
    assert unscoped["overall_score"] == 80.0
    assert unscoped["strict_score"] == 70.0
    assert unscoped["stats"]["open"] == 4
    assert unscoped["scan_count"] == 2
    assert set(unscoped["potentials"]) == {"python", "rust"}
    assert set(unscoped["scan_metadata"]) == {"source", "python", "rust"}
    assert unscoped["scan_coverage"] == original["scan_coverage"]
    assert unscoped["score_confidence"] == original["score_confidence"]

    # Explicit python narrows score, stats, queue, metadata, and evidence.
    assert python_doc["overall_score"] == 97.0
    assert python_doc["strict_score"] == 97.0
    assert python_doc["stats"]["open"] == 2
    assert python_doc["stats"]["total"] == 2
    assert python_doc["open_scope"] == {
        "in_scope": 2,
        "out_of_scope": 0,
        "global": 2,
    }
    assert python_doc["scan_count"] == 1
    assert python_doc["potentials"] == {"python": {"smells": 20}}
    assert python_doc["codebase_metrics"] == {
        "python": {"total_files": 10, "total_loc": 100, "total_directories": 2}
    }
    assert python_doc["scan_coverage"] == original["scan_coverage"]
    assert python_doc["score_confidence"]["status"] == "reduced"
    assert python_doc["score_confidence"]["confidence"] < 1.0
    assert set(python_doc["scan_metadata"]) == {"source", "python"}

    # Explicit rust gets rust's own score and evidence, never python's.
    assert rust_doc["overall_score"] == 99.7
    assert rust_doc["strict_score"] == 99.7
    assert rust_doc["stats"]["open"] == 2
    assert rust_doc["scan_count"] == 1
    assert rust_doc["potentials"] == {"rust": {"smells": 200}}
    assert rust_doc["codebase_metrics"] == {
        "rust": {"total_files": 5, "total_loc": 50, "total_directories": 1}
    }
    assert rust_doc["scan_coverage"] == {}
    assert rust_doc["score_confidence"]["status"] == "full"
    assert set(rust_doc["scan_metadata"]) == {"source", "rust"}

    assert python_doc["strict_score"] != rust_doc["strict_score"]
    assert python_doc["strict_score"] != unscoped["strict_score"]


def test_explicit_lang_terminal_matches_scoped_json(
    monkeypatch, capsys
) -> None:
    state = _multi_language_state()
    _install_runtime(monkeypatch, state)
    monkeypatch.setattr(flow_mod, "load_plan", lambda **_kwargs: {})
    monkeypatch.setattr(flow_mod, "write_status_query", lambda _request: None)

    outputs: dict[str, str] = {}
    for lang in ("python", "rust"):
        doc = _run_json(capsys, lang=lang)
        status_cmd_mod.cmd_status(
            SimpleNamespace(json=False, lang=lang, path=".")
        )
        output = capsys.readouterr().out
        outputs[lang] = output

        strict = display_score_int(doc["strict_score"])
        overall = display_score_int(doc["overall_score"])
        objective = display_score_int(doc["objective_score"])
        verified = display_score_int(doc["verified_strict_score"])
        assert (
            f"Scores: strict {strict}/100 · overall {overall}/100 · "
            f"objective {objective}/100 · verified {verified}/100"
        ) in output
        metrics = doc["codebase_metrics"][lang]
        assert (
            f"{metrics['total_files']} files · {metrics['total_loc']} LOC · "
            f"{metrics['total_directories']} dirs"
        ) in output
        assert "open (in-scope): 2" in output
        assert "open (in-scope): 4" not in output

    assert "Reduced coverage (python: smells)" in outputs["python"]
    assert "Incomplete scan (rust" not in outputs["python"]
    assert "Incomplete scan (rust" in outputs["rust"]
    assert "Reduced coverage (python: smells)" not in outputs["rust"]
    assert "10 files" not in outputs["rust"]
    assert "5 files" in outputs["rust"]


def test_explicit_lang_history_evidence_measures_without_fabricating_scan_count(
    monkeypatch, capsys
) -> None:
    state = _evidence_only_rust_state()
    original = copy.deepcopy(state)
    _install_runtime(monkeypatch, state)

    payload = _run_json(capsys, lang="rust")
    by_language = _run_by_language_json(monkeypatch, capsys, state)

    assert state == original
    assert payload["overall_score"] == 99.7
    assert payload["strict_score"] == 99.7
    assert payload["scan_count"] is None
    assert payload["last_scan"] == "2026-01-02T00:00:00+00:00"
    assert set(payload["scan_metadata"]) == {"source", "rust"}
    assert payload["scan_metadata"]["rust"]["last_scan"] == "2026-01-02T00:00:00+00:00"
    assert "scan_count" not in payload["scan_metadata"]["rust"]
    rust_row = next(
        row for row in by_language["languages"] if row["language"] == "rust"
    )
    assert rust_row["overall_score"] == payload["overall_score"]
    assert rust_row["strict_score"] == payload["strict_score"]
    assert rust_row["scan_count"] is None
    assert rust_row["last_scan"] == payload["last_scan"]


def test_explicit_lang_potential_timestamp_proves_scan_without_metadata(
    monkeypatch, capsys
) -> None:
    state = _evidence_only_rust_state()
    state["scan_history"] = [
        {"timestamp": "2026-01-01T00:00:00+00:00", "lang": "python", "open": 2}
    ]
    scan_time = "2026-01-03T00:00:00+00:00"
    state["potentials"]["rust"] = {
        "smells": {
            "value": 200,
            "unit": "checks",
            "scope": "project",
            "scan": scan_time,
            "complete": True,
            "scoped": None,
        }
    }
    _install_runtime(monkeypatch, state)

    payload = _run_json(capsys, lang="rust")
    by_language = _run_by_language_json(monkeypatch, capsys, state)

    assert payload["overall_score"] == 99.7
    assert payload["scan_count"] is None
    assert payload["last_scan"] == scan_time
    assert payload["scan_metadata"]["rust"] == {"last_scan": scan_time}
    rust_row = next(
        row for row in by_language["languages"] if row["language"] == "rust"
    )
    assert rust_row["overall_score"] == payload["overall_score"]
    assert rust_row["scan_count"] is None
    assert rust_row["last_scan"] == scan_time


def test_explicit_lang_and_by_language_match_mixed_case_history(
    monkeypatch, capsys
) -> None:
    state = _evidence_only_rust_state()
    state["scan_history"] = [
        {"timestamp": "2026-01-02T00:00:00+00:00", "lang": " Rust ", "open": 2},
        {"timestamp": "2026-01-01T00:00:00+00:00", "lang": "PYTHON", "open": 2},
    ]
    _install_runtime(monkeypatch, state)

    payload = _run_json(capsys, lang="rust")
    by_language = _run_by_language_json(monkeypatch, capsys, state)
    rust_row = next(
        row for row in by_language["languages"] if row["language"] == "rust"
    )

    assert payload["overall_score"] == 99.7
    assert payload["scan_count"] is None
    assert payload["last_scan"] == "2026-01-02T00:00:00+00:00"
    assert rust_row["overall_score"] == payload["overall_score"]
    assert rust_row["scan_count"] is None
    assert rust_row["last_scan"] == payload["last_scan"]


@pytest.mark.parametrize(
    "malformed_history",
    [17, {"lang": "rust", "timestamp": SCAN_TIME}],
)
def test_malformed_scan_history_is_ignored(
    monkeypatch, capsys, malformed_history
) -> None:
    state = _evidence_only_rust_state()
    state["scan_history"] = malformed_history
    _install_runtime(monkeypatch, state)

    payload = _run_json(capsys, lang="rust")
    by_language = _run_by_language_json(monkeypatch, capsys, state)
    rust_row = next(
        row for row in by_language["languages"] if row["language"] == "rust"
    )

    assert payload["scan_count"] is None
    assert payload["last_scan"] is None
    assert rust_row["scan_count"] is None
    assert rust_row["last_scan"] is None


@pytest.mark.parametrize(
    ("entry", "history_stamp", "expected_stamp"),
    [
        (
            {"scan_path": "."},
            "2026-01-02T00:00:00+00:00",
            "2026-01-02T00:00:00+00:00",
        ),
        (
            {"scan_path": ".", "last_scan": "2026-01-05T00:00:00+00:00"},
            "2026-01-02T00:00:00+00:00",
            "2026-01-05T00:00:00+00:00",
        ),
    ],
)
def test_incomplete_metadata_timestamp_uses_history_fallback(
    monkeypatch,
    capsys,
    entry,
    history_stamp,
    expected_stamp,
) -> None:
    state = _evidence_only_rust_state()
    state["scan_metadata"]["rust"] = copy.deepcopy(entry)
    state["scan_history"] = [
        {"timestamp": history_stamp, "lang": "rust", "open": 2}
    ]
    _install_runtime(monkeypatch, state)

    payload = _run_json(capsys, lang="rust")
    by_language = _run_by_language_json(monkeypatch, capsys, state)
    rust_row = next(
        row for row in by_language["languages"] if row["language"] == "rust"
    )

    assert payload["scan_count"] is None
    assert payload["last_scan"] == expected_stamp
    assert payload["scan_metadata"]["rust"]["last_scan"] == expected_stamp
    assert "scan_count" not in payload["scan_metadata"]["rust"]
    assert rust_row["scan_count"] is None
    assert rust_row["last_scan"] == expected_stamp


def test_explicit_lang_preserves_a_legacy_numeric_string_scan_count(
    monkeypatch, capsys
) -> None:
    state = _evidence_only_rust_state()
    state["scan_metadata"]["rust"] = scan_entry(1)
    state["scan_metadata"]["rust"]["scan_count"] = "2"
    _install_runtime(monkeypatch, state)

    payload = _run_json(capsys, lang="rust")
    by_language = _run_by_language_json(monkeypatch, capsys, state)
    rust_row = next(
        row for row in by_language["languages"] if row["language"] == "rust"
    )

    assert payload["scan_count"] == 2
    assert payload["scan_metadata"]["rust"]["scan_count"] == 2
    assert rust_row["scan_count"] == 2


@pytest.mark.parametrize(
    "marker_key", ["last_measurement_scan", "last_deferred_scan"]
)
def test_explicit_lang_does_not_publish_a_score_for_marker_only_project(
    monkeypatch, capsys, marker_key
) -> None:
    state = _multi_language_state()
    del state["scan_metadata"]["rust"]
    state["scan_metadata"][marker_key] = SCAN_TIME
    state["scan_history"] = [
        {"timestamp": SCAN_TIME, "lang": "python", "open": 2}
    ]
    _install_runtime(monkeypatch, state)

    payload = _run_json(capsys, lang="rust")
    by_language = _run_by_language_json(monkeypatch, capsys, state)
    rust_row = next(
        row for row in by_language["languages"] if row["language"] == "rust"
    )

    assert payload["overall_score"] is None
    assert payload["strict_score"] is None
    assert payload["scan_metadata"]["source"] == "empty"
    assert marker_key not in payload["scan_metadata"]
    assert rust_row["overall_score"] is None
    assert rust_row["strict_score"] is None


def test_explicit_lang_terminal_renders_unknown_scan_count_as_na(
    monkeypatch, capsys
) -> None:
    state = _evidence_only_rust_state()
    _install_runtime(monkeypatch, state)
    monkeypatch.setattr(flow_mod, "load_plan", lambda **_kwargs: {})
    monkeypatch.setattr(flow_mod, "write_status_query", lambda _request: None)

    status_cmd_mod.cmd_status(SimpleNamespace(json=False, lang="rust", path="."))
    output = capsys.readouterr().out

    assert "Scans: n/a | Last: 2026-01-02T00:00:00+00:00" in output
    assert "Scans: 0" not in output


def test_explicit_lang_keeps_a_known_zero_scan_count(
    monkeypatch, capsys
) -> None:
    state = _evidence_only_rust_state()
    state["scan_metadata"]["rust"] = scan_entry(0)
    state["codebase_metrics"] = {}
    _install_runtime(monkeypatch, state)
    monkeypatch.setattr(flow_mod, "load_plan", lambda **_kwargs: {})
    monkeypatch.setattr(flow_mod, "write_status_query", lambda _request: None)

    payload = _run_json(capsys, lang="rust")
    status_cmd_mod.cmd_status(SimpleNamespace(json=False, lang="rust", path="."))
    output = capsys.readouterr().out

    assert payload["scan_count"] == 0
    assert "Scans: 0 |" in output
    assert "Scans: n/a" not in output


def test_inferred_persisted_language_does_not_scope_dashboard(
    monkeypatch, capsys
) -> None:
    state = _multi_language_state()
    state["scan_metadata"]["python"]["last_scan"] = "2026-01-01T00:00:00+00:00"
    state["scan_metadata"]["rust"]["last_scan"] = "2026-02-01T00:00:00+00:00"
    _install_runtime(monkeypatch, state)

    args = SimpleNamespace(json=True)
    status_cmd_mod.cmd_status(args)
    payload = json.loads(capsys.readouterr().out)

    assert args.lang == "rust"
    assert payload["overall_score"] == 80.0
    assert payload["strict_score"] == 70.0
    assert payload["stats"]["open"] == 4
    assert payload["scan_count"] == 2
    assert set(payload["potentials"]) == {"python", "rust"}
    assert set(payload["scan_metadata"]) == {"source", "python", "rust"}


def test_absent_explicit_language_refuses_in_both_forms(
    monkeypatch, capsys
) -> None:
    state = _multi_language_state()
    _install_runtime(monkeypatch, state)

    for json_mode in (False, True):
        with pytest.raises(UsageError) as excinfo:
            status_cmd_mod.cmd_status(
                SimpleNamespace(json=json_mode, lang="typescript")
            )
        captured = capsys.readouterr()
        assert excinfo.value.exit_code == EXIT_USAGE
        assert "typescript" in excinfo.value.message
        assert "python, rust" in excinfo.value.message
        if json_mode:
            document = json.loads(captured.out)
            assert document["error"]["code"] == "usage"
            assert document["error"]["exit_code"] == EXIT_USAGE
            assert "typescript" in document["error"]["message"]
        else:
            assert captured.out == ""


def test_explicit_language_on_unattributed_legacy_state_keeps_whole_view(
    monkeypatch, capsys
) -> None:
    state = empty_state()
    state["scan_metadata"] = {
        "source": "scan",
        "unknown": scan_entry(1),
    }
    state["last_scan"] = SCAN_TIME
    state["stats"] = {"open": 1, "total": 1}
    state["overall_score"] = 42.0
    state["objective_score"] = 42.0
    state["strict_score"] = 40.0
    state["verified_strict_score"] = 40.0
    _install_runtime(monkeypatch, state)

    payload = _run_json(capsys, lang="rust")

    assert payload["overall_score"] == 42.0
    assert payload["strict_score"] == 40.0
    assert payload["scan_metadata"]["unknown"]["scan_count"] == 1
