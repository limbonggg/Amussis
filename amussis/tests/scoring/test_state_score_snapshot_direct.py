"""Direct coverage for the canonical state score snapshot facade."""

from __future__ import annotations

import amussis.state_score_snapshot as state_score_snapshot_mod
from amussis.engine._state.scoring import suppression_metrics as engine_suppression_metrics


def test_state_score_snapshot_loads_all_canonical_scores(monkeypatch) -> None:
    state = {"issues": {}}
    monkeypatch.setattr(state_score_snapshot_mod, "get_overall_score", lambda _state: 81.0)
    monkeypatch.setattr(state_score_snapshot_mod, "get_objective_score", lambda _state: 73.0)
    monkeypatch.setattr(state_score_snapshot_mod, "get_strict_score", lambda _state: 69.0)
    monkeypatch.setattr(
        state_score_snapshot_mod,
        "get_verified_strict_score",
        lambda _state: 64.0,
    )

    snapshot = state_score_snapshot_mod.score_snapshot(state)

    assert snapshot == state_score_snapshot_mod.ScoreSnapshot(
        overall=81.0,
        objective=73.0,
        strict=69.0,
        verified=64.0,
    )


def test_state_score_snapshot_reexports_public_helpers() -> None:
    assert state_score_snapshot_mod.suppression_metrics is engine_suppression_metrics
    assert "ScoreSnapshot" in state_score_snapshot_mod.__all__
    assert "score_snapshot" in state_score_snapshot_mod.__all__
    assert "suppression_metrics" in state_score_snapshot_mod.__all__

def test_measured_score_snapshot_abstains_when_no_scan_backed_the_state() -> None:
    """Never-scanned states carry placeholder zeros, not measurements.

    ``empty_state()`` seeds every score field with ``0``; a ``plan_reconstruction``
    state keeps them, and a renderer printing them claims a 0.0/100 result for a
    codebase nobody has scanned. The display-grade read must abstain instead.
    """
    from amussis.engine._state.schema import empty_state

    for source in ("empty", "plan_reconstruction"):
        state = empty_state()
        state["scan_metadata"] = {"source": source}
        snapshot = state_score_snapshot_mod.measured_score_snapshot(state)
        assert snapshot == (None, None, None, None), source


def test_measured_score_snapshot_returns_scores_after_a_scan() -> None:
    from amussis.engine._state.schema import empty_state

    state = empty_state()
    state["last_scan"] = "2026-11-21T12:00:00+00:00"
    state["scan_metadata"] = {"source": "scan"}
    for key, value in (
        ("overall_score", 85.0),
        ("objective_score", 88.0),
        ("strict_score", 80.0),
        ("verified_strict_score", 78.0),
    ):
        state[key] = value

    assert state_score_snapshot_mod.measured_score_snapshot(state) == (85.0, 88.0, 80.0, 78.0)
