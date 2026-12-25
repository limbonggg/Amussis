"""The ``status`` JSON contract: one gate, one envelope, one exit code.

``amussis status --json`` answered a never-scanned project with exit ``0``
and a payload of nulls, while ``amussis status`` refused the same project
with exit ``3``. A script asking for machine output therefore learned
nothing about the condition a human is told about -- and the null payload is
indistinguishable from "scanned, measured nothing".

The two JSON forms also published two different schemas. The by-language
payload carried ``languages``/``aggregate`` and no score keys at all, so a
consumer had to branch on the flag it passed instead of on the command.

These tests pin the fixed contract:

* one gate -- no scan means exit ``3`` in the plain form and in the JSON
  form, and the JSON refusal is a document a script can parse;
* one envelope -- both JSON forms carry the same top-level keys, and
  ``overall_score`` reads the same in both;
* nothing documented is lost -- the by-language rows and the aggregate stay
  where a consumer already looks for them.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.app.commands.helpers.command_runtime as command_runtime_mod
import amussis.app.commands.status.cmd as status_cmd_mod
from amussis.app.commands.helpers.by_language import language_score_row
from amussis.base.config import ConfigView
from amussis.base.exception_sets import EXIT_BLOCKED, ScanRequiredError
from amussis.state_io import empty_state

SCORE_KEYS = (
    "overall_score",
    "objective_score",
    "strict_score",
    "verified_strict_score",
)

COVERAGE_KEYS = ("scan_coverage", "score_confidence")

PLAIN_DETAIL_KEYS = (
    "dimension_scores",
    "score_breakdown",
    "score_evidence",
    "scorecard_dimensions",
    "subjective_measures",
    "potentials",
    "codebase_metrics",
    "stats",
    "open_scope",
    "suppression",
    "scan_count",
    "last_scan",
    "scan_metadata",
    *COVERAGE_KEYS,
)


def _runtime(*, state: dict | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        state=state if state is not None else empty_state(),
        config={},
        settings=ConfigView.from_mapping({}),
        state_path=None,
    )


def _reduced_coverage() -> tuple[dict, dict]:
    """The persisted coverage evidence a reduced scan writes."""
    record = {
        "detector": "smells",
        "status": "reduced",
        "confidence": 0.5,
        "reason": "ruff_unavailable",
    }
    scan_coverage = {
        "python": {
            "status": "reduced",
            "confidence": 0.5,
            "detectors": {"smells": dict(record)},
            "warnings": [dict(record)],
        }
    }
    score_confidence = {
        "confidence": 0.5,
        "detectors": [{"detector": "smells", "confidence": 0.5}],
    }
    return scan_coverage, score_confidence


def _scanned_state() -> dict:
    """A state a real scan could have written: measured scores, a timestamp."""
    state = empty_state()
    state["scan_metadata"] = {
        "source": "scan",
        "python": {
            "scan_count": 3,
            "last_scan": "2026-01-01T00:00:00+00:00",
            "scan_path": ".",
        },
    }
    state["overall_score"] = 80.0
    state["objective_score"] = 78.0
    state["strict_score"] = 70.0
    state["verified_strict_score"] = 65.0
    state["stats"] = {"open": 4, "total": 9}
    state["scan_coverage"], state["score_confidence"] = _reduced_coverage()
    return state


def _record(fid: str, lang: str, file: str) -> dict:
    return {
        "id": fid,
        "detector": "smells",
        "file": file,
        "lang": lang,
        "status": "open",
        "tier": 3,
    }


def _single_doc_state(overall: float = 80.0, strict: float = 70.0) -> dict:
    """The one project doc: whole-document scores, per-language evidence.

    Two open records per language (four open in the whole-document stats),
    per-language scan metadata and history rows, python's reduced-coverage
    evidence, and one whole-document score confidence.
    """
    state = empty_state()
    ts = "2026-01-01T00:00:00+00:00"
    state["last_scan"] = ts
    state["scan_count"] = 2
    state["overall_score"] = overall
    state["objective_score"] = overall
    state["strict_score"] = strict
    state["verified_strict_score"] = strict
    state["stats"] = {"open": 4, "total": 4}
    state["scan_metadata"] = {
        "source": "scan",
        "python": {"scan_count": 1, "last_scan": ts, "scan_path": "."},
        "rust": {"scan_count": 1, "last_scan": ts, "scan_path": "."},
    }
    state["scan_history"] = [
        {"timestamp": ts, "lang": "python", "open": 2},
        {"timestamp": ts, "lang": "rust", "open": 2},
    ]
    state["work_items"] = {
        "smells::a.py::x": _record("smells::a.py::x", "python", "a.py"),
        "smells::b.py::y": _record("smells::b.py::y", "python", "b.py"),
        "smells::a.rs::x": _record("smells::a.rs::x", "rust", "a.rs"),
        "smells::b.rs::y": _record("smells::b.rs::y", "rust", "b.rs"),
    }
    state["potentials"] = {"python": {"smells": 20}, "rust": {"smells": 200}}
    state["scan_coverage"], state["score_confidence"] = _reduced_coverage()
    return state


def _install_single_doc(monkeypatch, state: dict) -> None:
    """Make the by-language path read the one *state* doc, loaded once."""
    monkeypatch.setattr(status_cmd_mod, "load_state_read_only", lambda _path: state)


def _run_cli(project: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Run the real CLI in *project* and return the finished process."""
    env = dict(os.environ)
    env["AMUSSIS_ROOT"] = str(project)
    env["NO_COLOR"] = "1"
    return subprocess.run(
        [sys.executable, "-m", "amussis", *args],
        cwd=str(project),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
    )


def test_json_form_refuses_an_unscanned_project_with_exit_3(monkeypatch, capsys) -> None:
    """``status --json`` must refuse a never-scanned project, not answer it.

    It used to print a payload of nulls and exit ``0``, so a script could not
    tell "nothing has been scanned" from "nothing was found".
    """
    monkeypatch.setattr(
        status_cmd_mod, "command_runtime", lambda _args, **_kwargs: _runtime()
    )

    with pytest.raises(ScanRequiredError) as excinfo:
        status_cmd_mod.cmd_status(SimpleNamespace(json=True))

    assert excinfo.value.exit_code == EXIT_BLOCKED
    document = json.loads(capsys.readouterr().out)
    assert document["error"]["code"] == "blocked"
    assert document["error"]["exit_code"] == EXIT_BLOCKED
    assert "amussis scan" in document["error"]["message"]


def test_plain_form_refuses_an_unscanned_project_with_exit_3(monkeypatch, capsys) -> None:
    """The human form keeps its refusal: exit 3, and nothing on stdout."""
    monkeypatch.setattr(
        status_cmd_mod, "command_runtime", lambda _args, **_kwargs: _runtime()
    )

    with pytest.raises(ScanRequiredError) as excinfo:
        status_cmd_mod.cmd_status(SimpleNamespace(json=False))

    assert excinfo.value.exit_code == EXIT_BLOCKED
    assert capsys.readouterr().out == ""


def test_both_forms_refuse_with_the_same_condition(monkeypatch, capsys) -> None:
    """One precondition, one message: the JSON form learns what the human learns."""
    messages = {}
    for json_mode in (False, True):
        monkeypatch.setattr(
            status_cmd_mod, "command_runtime", lambda _args, **_kwargs: _runtime()
        )
        with pytest.raises(ScanRequiredError) as excinfo:
            status_cmd_mod.cmd_status(SimpleNamespace(json=json_mode))
        messages[json_mode] = excinfo.value.message
        capsys.readouterr()

    assert messages[True] == messages[False]


def test_by_language_json_form_refuses_with_a_machine_readable_error(
    monkeypatch, capsys
) -> None:
    """The per-language JSON form owes its caller a document, not prose."""
    monkeypatch.setattr(
        status_cmd_mod, "load_state_read_only", lambda _path: empty_state()
    )

    with pytest.raises(ScanRequiredError) as excinfo:
        status_cmd_mod.cmd_status(SimpleNamespace(json=True, by_language=True))

    assert excinfo.value.exit_code == EXIT_BLOCKED
    document = json.loads(capsys.readouterr().out)
    assert document["error"]["code"] == "blocked"
    assert document["error"]["exit_code"] == EXIT_BLOCKED
    assert "--by-language" in document["error"]["message"]


def test_cli_json_form_exits_3_and_prints_a_machine_readable_error(tmp_path: Path) -> None:
    """End to end: the process exit code is the taxonomy's blocked code."""
    result = _run_cli(tmp_path, "status", "--json")

    assert result.returncode == EXIT_BLOCKED, result.stderr
    document = json.loads(result.stdout)
    assert document["error"]["exit_code"] == EXIT_BLOCKED
    assert document["error"]["code"] == "blocked"
    assert "amussis scan" in document["error"]["message"]
    assert "No scans yet" in result.stderr


def test_cli_plain_form_exits_3_on_an_unscanned_project(tmp_path: Path) -> None:
    """End to end: the human form is unchanged -- exit 3, prose on stderr."""
    result = _run_cli(tmp_path, "status")

    assert result.returncode == EXIT_BLOCKED, result.stderr
    assert result.stdout == ""
    assert "No scans yet" in result.stderr


def test_both_json_forms_carry_the_same_envelope(monkeypatch, capsys, tmp_path) -> None:
    """One schema: the same top-level keys in both forms, whatever the flag."""
    state = _scanned_state()
    monkeypatch.setattr(
        status_cmd_mod,
        "command_runtime",
        lambda _args, **_kwargs: _runtime(state=state),
    )
    status_cmd_mod.cmd_status(SimpleNamespace(json=True))
    plain = json.loads(capsys.readouterr().out)

    _install_single_doc(monkeypatch, _single_doc_state())
    status_cmd_mod.cmd_status(SimpleNamespace(json=True, by_language=True))
    by_language = json.loads(capsys.readouterr().out)

    assert set(plain) == set(by_language)
    for key in SCORE_KEYS + COVERAGE_KEYS:
        assert key in plain
        assert key in by_language
    assert plain["scan_coverage"] == state["scan_coverage"]
    assert plain["score_confidence"] == state["score_confidence"]
    assert by_language["scan_coverage"] == {}
    assert by_language["score_confidence"] == {}


def test_both_json_forms_expose_the_same_overall_score(monkeypatch, capsys, tmp_path) -> None:
    """``overall_score`` is read the same way in both forms."""
    state = _scanned_state()
    monkeypatch.setattr(
        status_cmd_mod,
        "command_runtime",
        lambda _args, **_kwargs: _runtime(state=state),
    )
    status_cmd_mod.cmd_status(SimpleNamespace(json=True))
    plain = json.loads(capsys.readouterr().out)

    _install_single_doc(monkeypatch, _single_doc_state())
    status_cmd_mod.cmd_status(SimpleNamespace(json=True, by_language=True))
    by_language = json.loads(capsys.readouterr().out)

    assert plain["overall_score"] == 80.0
    assert by_language["overall_score"] == 80.0
    assert plain["strict_score"] == by_language["strict_score"] == 70.0
    # Evidence detail is single-form only: the plain form carries the
    # computed whole-document evidence, the by-language form keeps the
    # envelope's empty default (its rows own per-language detail).
    assert plain["score_evidence"]["measured_checks"] >= 0
    assert by_language["score_evidence"] is None


def test_plain_json_payload_keeps_its_published_keys(monkeypatch, capsys) -> None:
    """No documented key was renamed or dropped on the way to one envelope."""
    state = _scanned_state()
    monkeypatch.setattr(
        status_cmd_mod,
        "command_runtime",
        lambda _args, **_kwargs: _runtime(state=state),
    )

    status_cmd_mod.cmd_status(SimpleNamespace(json=True))
    plain = json.loads(capsys.readouterr().out)

    for key in SCORE_KEYS + PLAIN_DETAIL_KEYS:
        assert key in plain, key
    assert plain["overall_score"] == 80.0
    assert plain["scan_count"] == 3
    assert plain["last_scan"] == "2026-01-01T00:00:00+00:00"
    assert plain["stats"]["open"] == 4
    assert plain["scan_coverage"] == state["scan_coverage"]
    assert plain["score_confidence"] == state["score_confidence"]
    assert plain["scan_coverage"]["python"]["detectors"]["smells"]["reason"] == (
        "ruff_unavailable"
    )


def test_status_by_language_reads_state_once_without_runtime_reload(
    monkeypatch, capsys
) -> None:
    """The settings-only runtime call must not load state a second time."""
    doc = _single_doc_state()
    loads: list[object] = []
    monkeypatch.setattr(
        status_cmd_mod,
        "load_state_read_only",
        lambda path: loads.append(path) or doc,
    )

    def _must_not_load(_path):
        raise AssertionError("by-language reloaded state via command_runtime")

    monkeypatch.setattr(command_runtime_mod, "load_state_read_only", _must_not_load)

    status_cmd_mod.cmd_status(SimpleNamespace(json=True, by_language=True))
    payload = json.loads(capsys.readouterr().out)
    assert payload["languages"]
    assert len(loads) == 1

    status_cmd_mod.cmd_status(SimpleNamespace(json=False, by_language=True))
    out = capsys.readouterr().out
    assert "Amussis Status by Language" in out
    assert len(loads) == 2


def test_by_language_payload_carries_every_language_row(monkeypatch, capsys, tmp_path) -> None:
    """Nothing documented is lost: the rows and the aggregate stay reachable.

    Rows are derived from the one doc: each language's open count and scan
    evidence come from its own records and ``scan_metadata[lang]``, its
    ``scan_coverage`` is its own slice, and the envelope headline is the
    whole-document score -- the same number the plain form publishes.
    """
    doc = _single_doc_state()
    _install_single_doc(monkeypatch, doc)

    status_cmd_mod.cmd_status(SimpleNamespace(json=True, by_language=True))
    payload = json.loads(capsys.readouterr().out)

    expected_rows = [
        language_score_row(lang, doc) for lang in ("python", "rust")
    ]
    assert payload["languages"] == expected_rows
    assert [row["language"] for row in payload["languages"]] == ["python", "rust"]
    python_row, rust_row = payload["languages"]
    assert [row["open"] for row in payload["languages"]] == [2, 2]
    assert python_row["scan_coverage"] == {
        "python": doc["scan_coverage"]["python"]
    }
    assert rust_row["scan_coverage"] == {}
    # score_confidence is a whole-document measurement; every row carries
    # the doc it was derived from, so no row invents its own.
    assert python_row["score_confidence"] == doc["score_confidence"]
    assert rust_row["score_confidence"] == doc["score_confidence"]
    assert payload["scan_coverage"] == {}
    assert payload["score_confidence"] == {}
    assert payload["aggregate"]["method"] == "whole_document"
    assert payload["aggregate"]["language_count"] == 2
    assert payload["aggregate"]["overall_score"] == 80.0
    assert payload["aggregate"]["strict_score"] == 70.0
    assert payload["aggregate"]["open"] == 4
    assert payload["overall_score"] == payload["aggregate"]["overall_score"]
    assert payload["stats"]["open"] == payload["aggregate"]["open"]


def test_cli_both_json_forms_expose_overall_score_after_a_scan(tmp_path: Path) -> None:
    """End to end: both forms are valid JSON and both carry ``overall_score``."""
    (tmp_path / "main.py").write_text("x = 1\n", encoding="utf-8")
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    (state_dir / "state.json").write_text(
        json.dumps(_single_doc_state()), encoding="utf-8"
    )

    plain = _run_cli(tmp_path, "status", "--json")
    by_language = _run_cli(tmp_path, "status", "--by-language", "--json")

    assert plain.returncode == 0, plain.stderr
    assert by_language.returncode == 0, by_language.stderr
    plain_document = json.loads(plain.stdout)
    by_language_document = json.loads(by_language.stdout)
    assert plain_document["overall_score"] == 80.0
    assert by_language_document["overall_score"] == 80.0
    assert set(plain_document) == set(by_language_document)
    assert by_language_document["languages"][0]["language"] == "python"
    coverage, confidence = _reduced_coverage()
    for document in (plain_document, by_language_document["languages"][0]):
        assert document["scan_coverage"] == coverage
        assert document["score_confidence"] == confidence
