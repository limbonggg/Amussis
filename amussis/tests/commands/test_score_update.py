"""Tests for centralized print_score_update() helper."""

from __future__ import annotations

from amussis.app.commands.helpers.score_update import print_score_update
from amussis.base.config import ConfigView
from amussis.state import ScoreSnapshot


def _make_state(
    overall: float = 70.0,
    objective: float = 65.0,
    strict: float = 60.0,
    verified: float = 55.0,
) -> dict:
    """Build a minimal post-scan state dict with embedded scores.

    Scores only exist because a scan wrote them, so the fixture must look like
    one: ``scan_source`` reads ``last_scan``, and an empty ``scan_metadata``
    means the state is pre-scan -- the same placeholder state ``status`` used to
    print as ``overall 0.0/100``.
    """
    return {
        "issues": {},
        "stats": {},
        "last_scan": "2026-11-21T12:00:00+00:00",
        "scan_metadata": {"source": "scan"},
        "overall_score": overall,
        "objective_score": objective,
        "strict_score": strict,
        "verified_strict_score": verified,
    }


def test_print_score_update_shows_all_four_scores(capsys: object) -> None:
    state = _make_state()
    prev = ScoreSnapshot(overall=70.0, objective=65.0, strict=60.0, verified=55.0)
    print_score_update(state, prev)
    out = capsys.readouterr().out  # type: ignore[attr-defined]
    assert "overall" in out
    assert "objective" in out
    assert "strict" in out
    assert "verified" in out
    assert "Scores: strict 60/100" in out
    assert "overall 70/100" in out
    assert "objective 65/100" in out
    assert "verified 55/100" in out


def test_print_score_update_shows_positive_delta(capsys: object) -> None:
    state = _make_state(overall=75.0, objective=70.0, strict=65.0, verified=60.0)
    prev = ScoreSnapshot(overall=70.0, objective=65.0, strict=60.0, verified=55.0)
    print_score_update(state, prev)
    out = capsys.readouterr().out  # type: ignore[attr-defined]
    assert "+5.0" in out


def test_print_score_update_shows_negative_delta(capsys: object) -> None:
    state = _make_state(overall=65.0, objective=60.0, strict=55.0, verified=50.0)
    prev = ScoreSnapshot(overall=70.0, objective=65.0, strict=60.0, verified=55.0)
    print_score_update(state, prev)
    out = capsys.readouterr().out  # type: ignore[attr-defined]
    assert "-5.0" in out


def test_print_score_update_unavailable_scores(capsys: object) -> None:
    state = {"issues": {}, "stats": {}}
    prev = ScoreSnapshot(overall=None, objective=None, strict=None, verified=None)
    print_score_update(state, prev)
    out = capsys.readouterr().out  # type: ignore[attr-defined]
    assert "unavailable" in out


def test_print_score_update_custom_label(capsys: object) -> None:
    state = _make_state()
    prev = ScoreSnapshot(overall=70.0, objective=65.0, strict=60.0, verified=55.0)
    print_score_update(state, prev, label="Updated")
    out = capsys.readouterr().out  # type: ignore[attr-defined]
    assert "Updated:" in out


def test_print_score_update_never_says_target_reached_with_open_blocker(
    capsys: object,
) -> None:
    """A met target with an open tier-4 finding is not a green "reached"."""
    state = _make_state(strict=95.0)
    blocker = {
        "id": "security::src/app.py::sqli",
        "detector": "security",
        "status": "open",
        "tier": 4,
        "file": "src/app.py",
        "summary": "SQL injection",
        "detail": {},
    }
    state["issues"] = {blocker["id"]: blocker}
    state["work_items"] = {blocker["id"]: blocker}
    prev = ScoreSnapshot(overall=70.0, objective=65.0, strict=60.0, verified=55.0)

    print_score_update(state, prev, config=ConfigView.from_mapping({"target_strict_score": 85}))

    out = capsys.readouterr().out  # type: ignore[attr-defined]
    assert "reached!" not in out
    assert "above target" not in out
    assert "on target" not in out
    assert "blocker" in out
    assert "resolve or skip before stopping" in out


def test_reduced_confidence_with_open_blocker_keeps_dim_target(
    capsys: object,
) -> None:
    state = _make_state(strict=90.0)
    state["score_confidence"] = {"status": "reduced", "confidence": 0.5}
    blocker = {
        "id": "security::src/app.py::sqli",
        "detector": "security",
        "status": "open",
        "tier": 4,
        "file": "src/app.py",
        "summary": "SQL injection",
        "detail": {},
    }
    state["issues"] = {blocker["id"]: blocker}
    state["work_items"] = {blocker["id"]: blocker}
    prev = ScoreSnapshot(overall=70.0, objective=65.0, strict=60.0, verified=55.0)

    print_score_update(
        state, prev, config=ConfigView.from_mapping({"target_strict_score": 85})
    )

    out = capsys.readouterr().out  # type: ignore[attr-defined]
    assert "blocker" in out
    assert "Strict 90.0 (target: 85.0)" in out
    assert "above target" not in out
    assert "reached!" not in out


def test_unavailable_blocker_calculator_suppresses_target_reached(
    monkeypatch, capsys: object
) -> None:
    """Unknown blocker status must never read as zero blockers."""
    import amussis.intelligence.narrative.signals as signals_mod

    state = _make_state(strict=95.0)
    prev = ScoreSnapshot(overall=70.0, objective=65.0, strict=60.0, verified=55.0)

    def _unavailable(_issues):
        raise ValueError("blocker inventory unavailable")

    monkeypatch.setattr(signals_mod, "count_blocking_open", _unavailable)

    print_score_update(
        state, prev, config=ConfigView.from_mapping({"target_strict_score": 85})
    )

    captured = capsys.readouterr()  # type: ignore[attr-defined]
    assert "reached!" not in captured.out
    assert "Strict 95.0 (target: 85.0)" in captured.out
    assert "Could not determine open blockers" in captured.err
    assert "not claiming the target is reached" in captured.err


def test_score_update_never_shows_an_imperfect_score_as_perfect(capsys: object) -> None:
    """The quartet and the strict nudge agree, and neither invents a 100.0.

    99.96 is not a perfect score. Formatted raw it printed ``100.0/100``, and
    the nudge then read ``Strict 100.0 (target: 100.0)`` while still saying it
    had not reached the target -- a line that contradicts itself.
    """
    state = _make_state(overall=99.96, objective=99.96, strict=99.96, verified=99.96)
    prev = ScoreSnapshot(
        overall=99.96, objective=99.96, strict=99.96, verified=99.96
    )
    print_score_update(
        state, prev, config=ConfigView.from_mapping({"target_strict_score": 100})
    )

    out = capsys.readouterr().out  # type: ignore[attr-defined]
    assert "100/100" not in out
    assert "strict 99/100" in out
    assert "Strict 99.9 (target: 100.0)" in out
    assert "(+0.0)" not in out
    assert "(-0.0)" not in out
