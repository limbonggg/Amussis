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


def _incomplete_record(value: int, scope: str = "src/cleanzone") -> dict:
    return {
        "value": value,
        "unit": "check",
        "scope": scope,
        "scan": "2026-11-21T12:00:00+00:00",
        "complete": False,
        "scoped": {"value": value, "unit": "check", "scope": scope, "scan": "t"},
    }


def test_measured_score_snapshot_abstains_on_incomplete_only_potentials() -> None:
    """A first narrowed scan's stored scores are placeholders, not a 100.

    The stored aggregates were seeded by ``empty_state`` and never
    overwritten by a measurement (no dimension rows exist), so the
    display-grade snapshot must abstain exactly as it does for a
    never-scanned state — and name the scoped basis.
    """
    from amussis.engine._state.schema import empty_state

    state = empty_state()
    state["last_scan"] = "2026-11-21T12:00:00+00:00"
    state["scan_metadata"] = {"source": "scan"}
    state["potentials"] = {"python": {"unused": _incomplete_record(10)}}
    for key in ("overall_score", "objective_score", "strict_score", "verified_strict_score"):
        state[key] = 100.0
    state["dimension_scores"] = {}

    assert state_score_snapshot_mod.measured_score_snapshot(state) == (None, None, None, None)
    qualification = state_score_snapshot_mod.incomplete_scope_qualification(state)
    assert qualification is not None
    assert "src/cleanzone" in qualification


def test_measured_score_snapshot_abstains_even_with_dimension_rows() -> None:
    """Dimension rows from a dirty narrowed-first scan must not publish.

    Every readable potential is incomplete, so the headline rests on a
    pool-collapse measurement (the single dirty detector at 100% of the
    mechanical pool) even though dimension rows exist. The display-grade
    snapshot abstains; the raw stored numbers and dimension drill-down
    stay readable through ``score_snapshot`` and the persisted rows.
    """
    from amussis.engine._state.schema import empty_state

    state = empty_state()
    state["last_scan"] = "2026-11-21T12:00:00+00:00"
    state["scan_metadata"] = {"source": "scan"}
    state["potentials"] = {"python": {"unused": _incomplete_record(10)}}
    state["strict_score"] = 90.0
    state["overall_score"] = 90.0
    state["objective_score"] = 90.0
    state["verified_strict_score"] = 90.0
    state["dimension_scores"] = {"Code quality": {"score": 90.0}}

    assert state_score_snapshot_mod.measured_score_snapshot(state) == (
        None,
        None,
        None,
        None,
    )
    assert state_score_snapshot_mod.score_snapshot(state).strict == 90.0
    assert state["dimension_scores"]["Code quality"]["score"] == 90.0


def test_incomplete_scope_qualification_absent_for_complete_state() -> None:
    from amussis.engine._state.schema import empty_state

    state = empty_state()
    state["potentials"] = {
        "python": {
            "unused": {
                "value": 10,
                "unit": "check",
                "scope": "project",
                "scan": "t",
                "complete": True,
                "scoped": None,
            }
        }
    }

    assert state_score_snapshot_mod.incomplete_scope_qualification(state) is None
