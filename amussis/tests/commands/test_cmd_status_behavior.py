"""Behavior tests for status command runtime flow."""

from __future__ import annotations

import json

import pytest

from amussis.base.exception_sets import ScanRequiredError
from types import SimpleNamespace

from amussis.state_io import empty_state
import amussis.app.commands.status.cmd as status_cmd_mod


def _runtime(*, state: dict | None = None, config: dict | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        state=state if state is not None else empty_state(),
        config=config if config is not None else {},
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
    state["last_scan"] = "2026-01-01T00:00:00+00:00"
    state["scan_count"] = 7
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

    # The gate raises now, so the refusal propagates instead of the command
    # returning normally and the process exiting 0.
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
    assert captured["config"] == {"target_strict_score": 95}
    assert captured["stats"] == {"open": 3}
    assert captured["scorecard_dims"] == scorecard
    assert captured["subjective_measures"] == [{"name": "design", "subjective": True}]
    assert captured["suppression"] == {"x": 1}


def test_cmd_status_by_language_json_reports_rows_and_aggregate(
    monkeypatch,
    tmp_path,
    capsys,
) -> None:
    states = {}
    for lang, overall, strict in [("python", 80.0, 70.0), ("rust", 60.0, 50.0)]:
        state = empty_state()
        # A completed scan stamps ``last_scan`` alongside ``scan_count``; the
        # row reads scores through ``measured_score_snapshot``, which needs it.
        state["last_scan"] = "2026-01-01T00:00:00+00:00"
        state["scan_count"] = 1
        state["overall_score"] = overall
        state["objective_score"] = overall
        state["strict_score"] = strict
        state["verified_strict_score"] = strict
        state["stats"] = {"open": 2}
        states[lang] = state

    monkeypatch.setattr(status_cmd_mod, "detect_present_languages", lambda _root: ["python", "rust"])
    monkeypatch.setattr(
        status_cmd_mod,
        "language_state_path",
        lambda lang: tmp_path / f"state-{lang}.json",
    )
    for lang in states:
        (tmp_path / f"state-{lang}.json").write_text("{}")
    monkeypatch.setattr(
        status_cmd_mod,
        "load_state",
        lambda path: states[path.stem.removeprefix("state-")],
    )

    status_cmd_mod.cmd_status(SimpleNamespace(json=True, by_language=True))

    payload = json.loads(capsys.readouterr().out)
    assert [row["language"] for row in payload["languages"]] == ["python", "rust"]
    assert payload["aggregate"]["method"] == "equal_weight_per_scanned_language"
    assert payload["aggregate"]["overall_score"] == 70.0
    assert payload["aggregate"]["strict_score"] == 60.0

def test_cmd_status_by_language_never_fabricates_a_score(
    monkeypatch,
    tmp_path,
    capsys,
) -> None:
    """A language with no readable score must read ``n/a``, not ``0.0``.

    Two defects in one row. ``language_score_row`` read scores through
    ``score_snapshot``, which returns the empty-state ``0.0`` defaults for a
    language that has never been scored, so the aggregate averaged them in and
    one unscanned language reported the project as broken. And a persisted
    ``null`` score — which ``load_state`` keeps verbatim — reached the text
    renderer's ``:.1f`` and raised ``TypeError``, so the same state printed
    fine as ``--json`` and crashed the human path.
    """
    scored = empty_state()
    scored["last_scan"] = "2026-01-01T00:00:00+00:00"
    scored["scan_count"] = 1
    scored["overall_score"] = 80.0
    scored["objective_score"] = 80.0
    scored["strict_score"] = 70.0
    scored["verified_strict_score"] = 70.0
    scored["stats"] = {"open": 1}

    # A persisted ``null`` score survives ``load_state`` unchanged, so it is a
    # real document, not a fixture artefact: ``{"overall_score": null}``
    # round-trips through save/load and reaches the renderer as ``None``.
    unscored = empty_state()
    unscored["scan_count"] = 1
    unscored["overall_score"] = None
    unscored["strict_score"] = None
    unscored["stats"] = {"open": 0}

    # A language state that exists but has never been scanned keeps the
    # empty-state ``0.0`` defaults and no ``last_scan``. This row is the one
    # that discriminates the two snapshots: ``score_snapshot`` answers ``0.0``
    # for it, ``measured_score_snapshot`` answers ``None``.
    never_scanned = empty_state()
    never_scanned["scan_count"] = 1
    never_scanned["stats"] = {"open": 0}

    states = {"python": scored, "rust": unscored, "go": never_scanned}
    monkeypatch.setattr(
        status_cmd_mod,
        "detect_present_languages",
        lambda _root: ["python", "rust", "go"],
    )
    monkeypatch.setattr(
        status_cmd_mod,
        "language_state_path",
        lambda lang: tmp_path / f"state-{lang}.json",
    )
    for lang in states:
        (tmp_path / f"state-{lang}.json").write_text("{}")
    monkeypatch.setattr(
        status_cmd_mod,
        "load_state",
        lambda path: states[path.stem.removeprefix("state-")],
    )

    status_cmd_mod.cmd_status(SimpleNamespace(json=False, by_language=True))
    out = capsys.readouterr().out
    assert "rust: overall n/a, strict n/a" in out
    assert "rust: overall 0.0" not in out
    assert "go: overall n/a, strict n/a" in out
    assert "go: overall 0.0" not in out

    # The aggregate must average the measured language only, not count the
    # unscored one as a zero.
    status_cmd_mod.cmd_status(SimpleNamespace(json=True, by_language=True))
    payload = json.loads(capsys.readouterr().out)
    assert payload["aggregate"]["overall_score"] == 80.0
    assert payload["aggregate"]["strict_score"] == 70.0

def test_cmd_status_by_language_reads_unreadable_counts_as_na(
    monkeypatch,
    tmp_path,
    capsys,
) -> None:
    """A corrupt count is unknown, not zero, and must not crash the renderer.

    ``int(stats.get("open", 0) or 0)`` in ``language_score_row`` and
    ``int(row.get("scan_count", 0) or 0)`` in ``aggregate_language_scores``
    raised ``ValueError`` on a persisted ``"abc"`` -- the same crash class as
    the score fields -- and the text path printed the raw value.
    """
    measured = empty_state()
    measured["last_scan"] = "2026-01-01T00:00:00+00:00"
    # An unreadable scan_count cannot veto a language that carries a score.
    measured["scan_count"] = "abc"
    measured["overall_score"] = 80.0
    measured["objective_score"] = 80.0
    measured["strict_score"] = 70.0
    measured["verified_strict_score"] = 70.0
    measured["stats"] = {"open": "abc"}

    states = {"python": measured}
    monkeypatch.setattr(
        status_cmd_mod, "detect_present_languages", lambda _root: ["python"]
    )
    monkeypatch.setattr(
        status_cmd_mod,
        "language_state_path",
        lambda lang: tmp_path / f"state-{lang}.json",
    )
    (tmp_path / "state-python.json").write_text("{}")
    monkeypatch.setattr(
        status_cmd_mod,
        "load_state",
        lambda path: states[path.stem.removeprefix("state-")],
    )

    status_cmd_mod.cmd_status(SimpleNamespace(json=False, by_language=True))
    out = capsys.readouterr().out
    assert "open n/a, scans n/a" in out
    assert "open None" not in out
    assert "open abc" not in out

    status_cmd_mod.cmd_status(SimpleNamespace(json=True, by_language=True))
    payload = json.loads(capsys.readouterr().out)
    row = payload["languages"][0]
    assert row["open"] is None
    assert row["scan_count"] is None
    # A sum with an unknown addend is unknown, not smaller.
    assert payload["aggregate"]["open"] is None
    # The measured score still counts: the language was scanned.
    assert payload["aggregate"]["overall_score"] == 80.0
