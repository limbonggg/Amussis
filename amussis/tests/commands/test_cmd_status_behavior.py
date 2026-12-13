"""Behavior tests for status command runtime flow."""

from __future__ import annotations

import json

import pytest

from amussis.base.exception_sets import ScanRequiredError
from amussis.base.config import ConfigView
from types import SimpleNamespace

from amussis.state_io import empty_state
import amussis.app.commands.status.cmd as status_cmd_mod


def _runtime(*, state: dict | None = None, config: dict | None = None) -> SimpleNamespace:
    raw_config = config if config is not None else {}
    return SimpleNamespace(
        state=state if state is not None else empty_state(),
        config=raw_config,
        settings=ConfigView.from_mapping(raw_config),
        state_path=None,
    )


def test_cmd_status_json_mode_runs_the_scan_gate(monkeypatch, capsys) -> None:
    """The JSON form consults the gate, then answers a scanned project.

    It used to skip the gate entirely: a never-scanned project came back as
    exit ``0`` and a payload of nulls, which a script could not tell from
    "scanned, measured nothing". The gate now runs for the JSON form too, so
    the fixture below needs a real scan behind it -- and the gate call is
    recorded, because "the JSON form skips the gate" is the defect.
    """
    state = empty_state()
    state["scan_metadata"] = {
        "source": "scan",
        "python": {
            "scan_count": 7,
            "last_scan": "2026-01-01T00:00:00+00:00",
            "scan_path": ".",
        },
    }
    runtime = _runtime(state=state)

    monkeypatch.setattr(status_cmd_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(
        status_cmd_mod,
        "scorecard_dimensions_payload",
        lambda *_args, **_kwargs: [
            {"name": "api_surface", "subjective": True},
            {"name": "objective", "subjective": False},
        ],
    )
    monkeypatch.setattr(status_cmd_mod, "suppression_metrics", lambda _state: {})

    gated: list[dict] = []

    def _record_gate(_state: dict) -> None:
        gated.append(_state)

    monkeypatch.setattr(status_cmd_mod, "require_issue_inventory", _record_gate)

    status_cmd_mod.cmd_status(SimpleNamespace(json=True))
    payload = json.loads(capsys.readouterr().out)
    assert gated == [state]
    assert payload["scan_count"] == 7
    assert payload["subjective_measures"] == [{"name": "api_surface", "subjective": True}]


def test_cmd_status_terminal_mode_stops_when_scan_incomplete(monkeypatch) -> None:
    runtime = _runtime()
    monkeypatch.setattr(status_cmd_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(status_cmd_mod, "scorecard_dimensions_payload", lambda *_a, **_k: [])
    monkeypatch.setattr(status_cmd_mod, "suppression_metrics", lambda _state: {})
    def _refuse(_state) -> None:
        raise ScanRequiredError("No scans yet. Run: amussis scan")

    monkeypatch.setattr(status_cmd_mod, "require_issue_inventory", _refuse)

    called = {"rendered": False}

    def _render(*_args, **_kwargs) -> None:
        called["rendered"] = True

    monkeypatch.setattr(status_cmd_mod, "render_terminal_status", _render)

    with pytest.raises(ScanRequiredError):
        status_cmd_mod.cmd_status(SimpleNamespace(json=False))
    assert called["rendered"] is False


def test_cmd_status_terminal_mode_passes_computed_context(monkeypatch) -> None:
    state = empty_state()
    state["stats"] = {"open": 3}
    state["dimension_scores"] = {"code quality": {"score": 88.0}}
    runtime = _runtime(state=state, config={"target_strict_score": 95})

    scorecard = [
        {"name": "quality", "subjective": False},
        {"name": "design", "subjective": True},
    ]
    captured: dict[str, object] = {}

    monkeypatch.setattr(status_cmd_mod, "command_runtime", lambda _args: runtime)
    monkeypatch.setattr(
        status_cmd_mod,
        "scorecard_dimensions_payload",
        lambda *_args, **_kwargs: scorecard,
    )
    monkeypatch.setattr(status_cmd_mod, "suppression_metrics", lambda _state: {"x": 1})
    monkeypatch.setattr(status_cmd_mod, "require_issue_inventory", lambda _state: True)

    def _render(args, **kwargs) -> None:
        captured["args"] = args
        captured.update(kwargs)

    monkeypatch.setattr(status_cmd_mod, "render_terminal_status", _render)

    args = SimpleNamespace(json=False)
    status_cmd_mod.cmd_status(args)

    assert captured["args"] is args
    assert captured["state"] is state
    assert captured["config"] is runtime.settings
    assert captured["config"].target_strict_score == 95
    assert captured["stats"] == {"open": 3}
    assert captured["scorecard_dims"] == scorecard
    assert captured["subjective_measures"] == [{"name": "design", "subjective": True}]
    assert captured["suppression"] == {"x": 1}


def _record(fid: str, lang: str, file: str) -> dict:
    return {
        "id": fid,
        "detector": "smells",
        "file": file,
        "lang": lang,
        "status": "open",
        "tier": 3,
    }


def _single_doc_state() -> dict:
    """One project doc holding two scanned languages.

    Whole-document score fields are the project headline; per-language scan
    evidence lives in ``scan_metadata[lang]`` and in the records themselves.
    Python has the same single open finding as rust but a tenth of the
    potential, so its record-derived score must read lower.
    """
    state = empty_state()
    state["last_scan"] = "2026-01-01T00:00:00+00:00"
    state["scan_count"] = 2
    state["overall_score"] = 70.0
    state["objective_score"] = 70.0
    state["strict_score"] = 60.0
    state["verified_strict_score"] = 60.0
    state["stats"] = {"open": 2, "total": 2}
    ts = "2026-01-01T00:00:00+00:00"
    state["scan_metadata"] = {
        "source": "scan",
        "python": {"scan_count": 1, "last_scan": ts, "scan_path": "."},
        "rust": {"scan_count": 1, "last_scan": ts, "scan_path": "."},
    }
    state["work_items"] = {
        "smells::a.py::x": _record("smells::a.py::x", "python", "a.py"),
        "smells::b.rs::y": _record("smells::b.rs::y", "rust", "b.rs"),
    }
    state["potentials"] = {"python": {"smells": 10}, "rust": {"smells": 100}}
    return state


def test_cmd_status_by_language_json_reports_rows_and_aggregate(
    monkeypatch,
    tmp_path,
    capsys,
) -> None:
    doc = _single_doc_state()
    loads: list[object] = []

    def _load(path):
        loads.append(path)
        return doc

    monkeypatch.setattr(status_cmd_mod, "load_state", _load)

    status_cmd_mod.cmd_status(SimpleNamespace(json=True, by_language=True))

    payload = json.loads(capsys.readouterr().out)
    # One load of the one project state file feeds every row.
    assert len(loads) == 1
    assert loads[0].name == "state.json"
    assert [row["language"] for row in payload["languages"]] == ["python", "rust"]
    assert [row["open"] for row in payload["languages"]] == [1, 1]
    assert [row["scan_count"] for row in payload["languages"]] == [1, 1]
    python_row, rust_row = payload["languages"]
    assert python_row["strict_score"] < rust_row["strict_score"]
    assert payload["aggregate"]["method"] == "whole_document"
    assert payload["aggregate"]["overall_score"] == 70.0
    assert payload["aggregate"]["strict_score"] == 60.0
    assert payload["aggregate"]["open"] == 2
    assert payload["overall_score"] == 70.0

def test_cmd_status_by_language_never_fabricates_a_score(
    monkeypatch,
    tmp_path,
    capsys,
) -> None:
    """A language with records but no scan evidence must read ``n/a``.

    Per-language scores are derived from the one doc's records and
    per-language scan metadata. A language that only ever contributed
    records (say, an import) has no scan behind it, so its row carries no
    measured score -- never a fabricated ``0.0`` or the project headline
    borrowed from another language.
    """
    doc = _single_doc_state()
    doc["overall_score"] = 80.0
    doc["objective_score"] = 80.0
    doc["strict_score"] = 70.0
    doc["verified_strict_score"] = 70.0
    # Rust keeps its record but loses every trace of a scan: no metadata,
    # no history row, no potentials.
    del doc["scan_metadata"]["rust"]
    del doc["potentials"]["rust"]
    doc["scan_history"] = [
        {"timestamp": "2026-01-01T00:00:00+00:00", "lang": "python"}
    ]

    monkeypatch.setattr(status_cmd_mod, "load_state", lambda _path: doc)

    status_cmd_mod.cmd_status(SimpleNamespace(json=False, by_language=True))
    out = capsys.readouterr().out
    assert "rust: overall n/a, strict n/a" in out
    assert "rust: overall 0.0" not in out
    assert "python: overall n/a" not in out

    status_cmd_mod.cmd_status(SimpleNamespace(json=True, by_language=True))
    payload = json.loads(capsys.readouterr().out)
    rows = {row["language"]: row for row in payload["languages"]}
    assert rows["rust"]["overall_score"] is None
    assert rows["rust"]["strict_score"] is None
    assert payload["aggregate"]["overall_score"] == 80.0
    assert payload["aggregate"]["strict_score"] == 70.0

def test_cmd_status_by_language_reads_unreadable_counts_as_na(
    monkeypatch,
    tmp_path,
    capsys,
) -> None:
    """A corrupt count is unknown, not zero, and must not crash the renderer.

    The per-language scan count comes from the doc's per-language scan
    metadata: a persisted ``"abc"`` there reads as unknown (``n/a``), never
    as zero and never as a crash. The open count is tallied from records,
    so it stays exact even when the persisted whole-document stats total
    is unreadable; that total then reads unknown in the aggregate instead
    of being summed from an unknown addend. A non-record entry in the
    inventory is skipped, not fatal.
    """
    doc = _single_doc_state()
    doc["overall_score"] = 80.0
    doc["objective_score"] = 80.0
    doc["strict_score"] = 70.0
    doc["verified_strict_score"] = 70.0
    doc["stats"] = {"open": "abc"}
    doc["scan_metadata"] = {
        "source": "scan",
        "python": {
            "scan_count": "abc",
            "last_scan": "2026-01-01T00:00:00+00:00",
            "scan_path": ".",
        },
    }
    doc["work_items"] = {
        "smells::a.py::x": _record("smells::a.py::x", "python", "a.py"),
        "junk": "not-a-record",
    }
    doc["potentials"] = {"python": {"smells": 10}}

    monkeypatch.setattr(status_cmd_mod, "load_state", lambda _path: doc)

    status_cmd_mod.cmd_status(SimpleNamespace(json=False, by_language=True))
    out = capsys.readouterr().out
    assert "open 1, scans n/a" in out
    assert "open None" not in out
    assert "open abc" not in out

    status_cmd_mod.cmd_status(SimpleNamespace(json=True, by_language=True))
    payload = json.loads(capsys.readouterr().out)
    row = payload["languages"][0]
    assert row["open"] == 1
    assert row["scan_count"] is None
    assert payload["aggregate"]["open"] is None
    assert payload["aggregate"]["overall_score"] == 80.0


def test_cmd_status_by_language_history_only_language_reads_no_score(
    monkeypatch,
    capsys,
) -> None:
    """History proves a scan happened; it cannot fabricate its score.

    A language whose only trace is a scan-history row (no potentials, no
    records) has no denominator to score against: its row carries unknown
    scores and an unknown scan count (capped history counts are a lower
    bound, never a total), with only the last-scan stamp readable.
    """
    doc = _single_doc_state()
    doc["scan_history"] = [
        {"timestamp": "2026-01-02T00:00:00+00:00", "lang": "rust"}
    ]
    doc["work_items"] = {
        "smells::a.py::x": _record("smells::a.py::x", "python", "a.py")
    }
    doc["potentials"] = {"python": {"smells": 10}}
    doc["scan_metadata"] = {
        "source": "scan",
        "python": {
            "scan_count": 1,
            "last_scan": "2026-01-01T00:00:00+00:00",
            "scan_path": ".",
        },
    }

    monkeypatch.setattr(status_cmd_mod, "load_state", lambda _path: doc)

    status_cmd_mod.cmd_status(SimpleNamespace(json=True, by_language=True))
    payload = json.loads(capsys.readouterr().out)
    rows = {row["language"]: row for row in payload["languages"]}
    assert rows["rust"]["overall_score"] is None
    assert rows["rust"]["strict_score"] is None
    assert rows["rust"]["scan_count"] is None
    assert rows["rust"]["last_scan"] == "2026-01-02T00:00:00+00:00"
    assert rows["rust"]["open"] == 0
    assert rows["python"]["overall_score"] is not None
