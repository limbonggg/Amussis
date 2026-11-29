"""Canonical score snapshot helpers for state-derived scoring reads."""

from __future__ import annotations

from typing import NamedTuple

from amussis.engine._state.schema import StateModel, scan_metrics_available
from amussis.engine._state.schema_scores import (
    get_objective_score,
    get_overall_score,
    get_strict_score,
    get_verified_strict_score,
)
from amussis.engine._state.scoring import suppression_metrics


class ScoreSnapshot(NamedTuple):
    """All four canonical scores from a single state dict."""

    overall: float | None
    objective: float | None
    strict: float | None
    verified: float | None


def score_snapshot(state: StateModel) -> ScoreSnapshot:
    """Load all four canonical scores from `state` in one call."""
    return ScoreSnapshot(
        overall=get_overall_score(state),
        objective=get_objective_score(state),
        strict=get_strict_score(state),
        verified=get_verified_strict_score(state),
    )


def measured_score_snapshot(state: StateModel) -> ScoreSnapshot:
    """Display-grade snapshot: all-None unless a scan measured the scores.

    ``empty_state()`` seeds the four score fields with ``0`` so arithmetic on a
    fresh state needs no ``None`` guards. That placeholder is not a measurement,
    and a renderer that prints it claims "this codebase scores 0.0/100" -- the
    opposite of "nobody has scanned it". A ``plan_reconstruction`` state is the
    visible case: its issues are rebuilt from a saved plan, no scan has run, and
    the header contradicted the metrics line printed right beneath it.
    """
    if not scan_metrics_available(state):
        return ScoreSnapshot(None, None, None, None)
    return score_snapshot(state)


__all__ = [
    "ScoreSnapshot",
    "get_objective_score",
    "get_overall_score",
    "get_strict_score",
    "get_verified_strict_score",
    "measured_score_snapshot",
    "score_snapshot",
    "suppression_metrics",
]
