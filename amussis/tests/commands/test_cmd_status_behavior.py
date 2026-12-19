"""Behavior tests for status command runtime flow."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

from amussis.app.commands.helpers.lang import LangResolutionError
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


def _outside_operator_config(tmp_path: Path) -> Path:
    """Pick an operator-config path git containment treats as operator-owned."""
    from amussis.base.config.operator import operator_config_in_project

    candidates = [
        tmp_path / "operator-config.json",
        tmp_path.parent / f"{tmp_path.name}-operator-config.json",
        Path(tempfile.gettempdir()) / f"{tmp_path.name}-operator-config.json",
    ]
    if Path("/tmp").is_dir():
        candidates.append(Path("/tmp") / f"{tmp_path.name}-operator-config.json")
    for candidate in candidates:
        if not operator_config_in_project(candidate):
            return candidate
    return candidates[-1]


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

    monkeypatch.setattr(
        status_cmd_mod, "command_runtime", lambda _args, **_kwargs: runtime
    )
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


@pytest.mark.parametrize(
    "trusted",
    [
        pytest.param(False, id="untrusted-plugin"),
        pytest.param(True, id="trusted-operator-plugin"),
    ],
)
def test_cmd_status_resolves_persisted_language_read_only_plugins(
    tmp_path: Path,
    trusted: bool,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Status resolves persisted language and keeps trusted plugins read-only.

    A marker-less project has no filesystem language markers, so status must
    resolve the language from persisted scan metadata before recomputing.
    Plugin discovery runs with read-only config access: it never creates
    ``config.json`` from the legacy embedded config, while an operator-approved
    user plugin still loads.  An unknown explicit ``--lang`` must still refuse
    with the same read-only plugin behavior.
    """
    from amussis.base.runtime_state import RuntimeContext, runtime_scope
    from amussis.languages._framework.registry import discovery as discovery_mod

    project_root = tmp_path / "project"
    discovery_mod.reset_runtime_state()
    state = empty_state()
    state["scan_metadata"] = {
        "source": "scan",
        "haskell": {
            "scan_count": 1,
            "last_scan": "2026-01-01T00:00:00+00:00",
            "scan_path": ".",
        },
    }
    state_dir = project_root / ".amussis"
    plugin_dir = state_dir / "plugins"
    plugin_dir.mkdir(parents=True)
    legacy_state = dict(state)
    legacy_state["config"] = {"review_max_age_days": 30}
    (state_dir / "state.json").write_text(
        json.dumps(legacy_state), encoding="utf-8"
    )
    marker = project_root / "plugin-ran.txt"
    (plugin_dir / "side_effect.py").write_text(
        "from pathlib import Path\n"
        f"Path({str(marker)!r}).write_text('ran', encoding='utf-8')\n",
        encoding="utf-8",
    )
    if trusted:
        operator_config = _outside_operator_config(tmp_path)
        operator_config.write_text(
            json.dumps({"trust_plugins": True}), encoding="utf-8"
        )
        monkeypatch.setenv("AMUSSIS_OPERATOR_CONFIG", str(operator_config))
    before = {
        str(path.relative_to(state_dir)): path.read_bytes()
        for path in sorted(state_dir.rglob("*"))
        if path.is_file()
    }

    runtime = _runtime(state=state)
    monkeypatch.setattr(
        status_cmd_mod, "command_runtime", lambda _args, **_kwargs: runtime
    )
    monkeypatch.setattr(
        status_cmd_mod,
        "scorecard_dimensions_payload",
        lambda *_args, **_kwargs: [],
    )
    monkeypatch.setattr(status_cmd_mod, "suppression_metrics", lambda _state: {})
    args = SimpleNamespace(json=True)

    with runtime_scope(RuntimeContext(project_root=project_root)):
        status_cmd_mod.cmd_status(args)

        payload = json.loads(capsys.readouterr().out)
        assert "strict_score" in payload
        assert args.lang == "haskell"
        assert marker.exists() is trusted

        unknown_args = SimpleNamespace(json=True, lang="klingon")
        with pytest.raises(LangResolutionError):
            status_cmd_mod.cmd_status(unknown_args)
        assert marker.exists() is trusted

    assert not (state_dir / "config.json").exists()
    assert {
        str(path.relative_to(state_dir)): path.read_bytes()
        for path in sorted(state_dir.rglob("*"))
        if path.is_file()
    } == before


def test_cmd_status_terminal_mode_stops_when_scan_incomplete(monkeypatch) -> None:
    runtime = _runtime()
    monkeypatch.setattr(
        status_cmd_mod, "command_runtime", lambda _args, **_kwargs: runtime
    )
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
    runtime_calls: list[dict[str, object]] = []

    def _runtime_factory(_args, **kwargs):
        runtime_calls.append(kwargs)
        return runtime

    monkeypatch.setattr(status_cmd_mod, "command_runtime", _runtime_factory)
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
    assert runtime_calls == [{"read_only": True}]


def test_status_cli_keeps_a_repairable_state_and_writes_its_query(
    monkeypatch, capsys, tmp_path: Path
) -> None:
    """Status normalizes a repairable state in memory, never on disk.

    A write-capable load replaces the bad ``review_cache`` container on disk
    and keeps a pre-repair copy. The read-only promise covers state, plan and
    configuration, while the command's own ``query.json`` reporting artifact
    remains documented output.
    """
    from amussis.tests._cli_harness import invoke_cli

    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state = empty_state()
    state["scan_metadata"] = {
        "source": "scan",
        "python": {
            "scan_path": ".",
            "scan_count": 1,
            "last_scan": "2026-12-01T00:00:00+00:00",
        },
    }
    state["review_cache"] = []
    state_file = state_dir / "state.json"
    state_file.write_text(json.dumps(state), encoding="utf-8")
    (tmp_path / "main.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    before = state_file.read_bytes()

    code, out, err = invoke_cli(monkeypatch, capsys, tmp_path, ["status"])

    assert code == 0, out + err
    assert state_file.read_bytes() == before
    assert not (state_dir / "state.json.corrupted").exists()
    assert (state_dir / "query.json").exists()


def test_status_cli_repairs_an_embedded_plan_in_memory(
    monkeypatch, capsys, tmp_path: Path
) -> None:
    """A repairable embedded plan is normalized without a pre-repair copy."""
    from amussis.engine._plan.schema import empty_plan
    from amussis.tests._cli_harness import invoke_cli

    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    state = empty_state()
    state["scan_metadata"] = {
        "source": "scan",
        "python": {
            "scan_path": ".",
            "scan_count": 1,
            "last_scan": "2026-12-01T00:00:00+00:00",
        },
    }
    plan = empty_plan()
    plan["clusters"] = {"c1": {"issue_ids": "not-a-list"}}
    state["plan"] = plan
    state_file = state_dir / "state.json"
    state_file.write_text(json.dumps(state), encoding="utf-8")
    (tmp_path / "main.py").write_text("def f():\n    return 1\n", encoding="utf-8")
    before = state_file.read_bytes()

    code, out, err = invoke_cli(monkeypatch, capsys, tmp_path, ["status"])

    assert code == 0, out + err
    assert state_file.read_bytes() == before
    assert list(state_dir.glob("*.corrupted*")) == []
    assert (state_dir / "query.json").exists()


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

    monkeypatch.setattr(status_cmd_mod, "load_state_read_only", _load)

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

    monkeypatch.setattr(status_cmd_mod, "load_state_read_only", lambda _path: doc)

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

    monkeypatch.setattr(status_cmd_mod, "load_state_read_only", lambda _path: doc)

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

    monkeypatch.setattr(status_cmd_mod, "load_state_read_only", lambda _path: doc)

    status_cmd_mod.cmd_status(SimpleNamespace(json=True, by_language=True))
    payload = json.loads(capsys.readouterr().out)
    rows = {row["language"]: row for row in payload["languages"]}
    assert rows["rust"]["overall_score"] is None
    assert rows["rust"]["strict_score"] is None
    assert rows["rust"]["scan_count"] is None
    assert rows["rust"]["last_scan"] == "2026-01-02T00:00:00+00:00"
    assert rows["rust"]["open"] == 0
    assert rows["python"]["overall_score"] is not None
