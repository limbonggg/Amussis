"""Legacy `amussis.state_scoring` wrapper.

Prefer `amussis.state_score_snapshot` in new code. This module stays as a
compatibility entrypoint for older imports.
"""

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
    "ScoreSnapshot",
    "get_objective_score",
    "get_overall_score",
    "get_strict_score",
    "get_verified_strict_score",
    "measured_score_snapshot",
    "score_snapshot",
    "suppression_metrics",
]
