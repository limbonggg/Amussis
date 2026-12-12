"""Scoring facade: public door for the private scoring internals.

Re-exports the scoring reads commands need (health breakdowns, scoring
impacts, scoring policy metadata, detector potential merging, score recompute)
so callers never reach into ``amussis.engine._scoring`` or
``amussis.engine._state`` directly.  ``score_snapshot`` and
``measured_score_snapshot`` are re-exported from
``amussis.state_score_snapshot``, which owns their single implementation —
patching its getters is the one monkeypatch seam every importer shares.
"""

from __future__ import annotations

from amussis.engine._scoring.detection import merge_potentials
from amussis.engine._scoring.policy.core import (
    DIMENSIONS,
    MECHANICAL_WEIGHT_FRACTION,
    SUBJECTIVE_WEIGHT_FRACTION,
)
from amussis.engine._scoring.results.core import (
    channel_scoring_view,
    compute_health_breakdown,
    compute_score_impact,
    get_dimension_for_detector,
)
from amussis.engine._scoring.state_integration import (
    rebuild_strict_dimension_payload,
    recompute_stats,
)
from amussis.engine._scoring.subjective.core import (
    DISPLAY_NAMES,
    placeholder_assessment,
)
from amussis.state_score_snapshot import (
    ScoreSnapshot,
    get_objective_score,
    get_overall_score,
    get_strict_score,
    get_verified_strict_score,
    measured_score_snapshot,
    score_snapshot,
    suppression_metrics,
)


__all__ = [
    "DISPLAY_NAMES",
    "DIMENSIONS",
    "MECHANICAL_WEIGHT_FRACTION",
    "SUBJECTIVE_WEIGHT_FRACTION",
    "ScoreSnapshot",
    "channel_scoring_view",
    "compute_health_breakdown",
    "compute_score_impact",
    "get_dimension_for_detector",
    "get_objective_score",
    "get_overall_score",
    "get_strict_score",
    "get_verified_strict_score",
    "measured_score_snapshot",
    "merge_potentials",
    "placeholder_assessment",
    "rebuild_strict_dimension_payload",
    "recompute_stats",
    "score_snapshot",
    "suppression_metrics",
]
