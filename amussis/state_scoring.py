"""Public score-only facade over the private scoring and state-score internals.

Prefer `amussis.state_score_snapshot` for the canonical four-score snapshot.
This module is the scoring facade: it re-exports the scoring reads commands
need (health breakdowns, scoring impacts, scoring policy metadata, detector
potential merging, score recompute) so callers never reach into
`amussis.engine._scoring` or `amussis.engine._state` directly.  It stays the
compatibility entrypoint for older `amussis.state_scoring` imports.
"""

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
from amussis.engine._scoring.subjective.core import DISPLAY_NAMES
from amussis.engine._state.schema import scan_metrics_available
from amussis.state_score_snapshot import (
    ScoreSnapshot,
    get_objective_score,
    get_overall_score,
    get_strict_score,
    get_verified_strict_score,
    suppression_metrics,
)

def score_snapshot(state):
    """Load all four canonical scores while honoring local monkeypatches."""
    return ScoreSnapshot(
        overall=get_overall_score(state),
        objective=get_objective_score(state),
        strict=get_strict_score(state),
        verified=get_verified_strict_score(state),
    )

def measured_score_snapshot(state):
    """All-None unless a scan measured the scores; honors local monkeypatches.

    Mirrors `amussis.state_score_snapshot.measured_score_snapshot` (see the
    rationale there) but reads the getters through this module, the same way
    `score_snapshot` above does.
    """
    if not scan_metrics_available(state):
        return ScoreSnapshot(None, None, None, None)
    return score_snapshot(state)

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
    "rebuild_strict_dimension_payload",
    "recompute_stats",
    "score_snapshot",
    "suppression_metrics",
]
