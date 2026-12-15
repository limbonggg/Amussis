"""Canonical score snapshot helpers for state-derived scoring reads."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from amussis.engine.contracts.state_reads import (
    scan_metrics_available as _scan_metrics_available,
)
from amussis.engine.potential_api import (
    incomplete_scope_qualification as _incomplete_scope_qualification,
    only_incomplete_potentials as _only_incomplete_potentials,
)
from amussis.engine._state.schema_scores import (
    ScoreSnapshot,
    get_objective_score,
    get_overall_score,
    get_strict_score,
    get_verified_strict_score,
)
from amussis.engine._state.scoring import suppression_metrics


def score_snapshot(state: Mapping[str, Any]) -> ScoreSnapshot:
    """Load all four canonical scores from `state` in one call."""
    return ScoreSnapshot(
        overall=get_overall_score(state),
        objective=get_objective_score(state),
        strict=get_strict_score(state),
        verified=get_verified_strict_score(state),
    )


def measured_score_snapshot(state: Mapping[str, Any]) -> ScoreSnapshot:
    """Display-grade snapshot: all-None unless a scan measured the scores.

    ``empty_state()`` seeds the four score fields with ``0`` so arithmetic on a
    fresh state needs no ``None`` guards. That placeholder is not a measurement,
    and a renderer that prints it claims "this codebase scores 0.0/100" -- the
    opposite of "nobody has scanned it". A ``plan_reconstruction`` state is the
    visible case: its issues are rebuilt from a saved plan, no scan has run, and
    the header contradicted the metrics line printed right beneath it.
    """
    if not _scan_metrics_available(state):
        return ScoreSnapshot(None, None, None, None)
    if _only_incomplete_measurement(state):
        return ScoreSnapshot(None, None, None, None)
    return score_snapshot(state)


def _only_incomplete_measurement(state: Mapping[str, Any]) -> bool:
    """Whether the headline rests on incomplete potentials alone.

    Abstain whenever every readable entry is incomplete, regardless of
    dimension rows: a dirty narrowed-first scan still produces dimension
    rows from its single dirty detector, and letting those rows make the
    headline readable would publish a pool-collapse score (one detector
    at 100% of the mechanical pool) as a project measurement. The raw
    stored numbers stay in ``score_snapshot`` and the dimension drill-down;
    the display-grade snapshot answers ``None``.
    """
    from amussis.base.coercions import coerce_mapping

    return _only_incomplete_potentials(coerce_mapping(state.get("potentials")))


def incomplete_scope_qualification(state: Mapping[str, Any]) -> str | None:
    """Visible scope note for a state measured only by incomplete headlines."""
    from amussis.base.coercions import coerce_mapping

    return _incomplete_scope_qualification(coerce_mapping(state.get("potentials")))

__all__ = [
    "ScoreSnapshot",
    "get_objective_score",
    "get_overall_score",
    "get_strict_score",
    "get_verified_strict_score",
    "incomplete_scope_qualification",
    "measured_score_snapshot",
    "score_snapshot",
    "suppression_metrics",
]
