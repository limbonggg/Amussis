"""P5 — health-breakdown entries must carry the same status truth as ``dimension_scores``.

``amussis status --json`` emits ``dimension_scores`` and ``score_breakdown``
side by side.  A dimension this scan did not measure is carried forward at
full weight; ``dimension_scores`` marks it with ``carried_forward`` plus the
``"carried_forward"`` status token, but ``HealthBreakdownEntry`` used to drop
both — a row at full weight with nothing saying the value is a prior-scan
one.  These tests pin the mark, the full-weight invariant it must not undo,
and the agreement between the two fields of one payload.
"""

from __future__ import annotations

from amussis.engine._scoring.results.health import compute_health_breakdown
from amussis.engine._scoring.state_integration import _update_objective_health
from amussis.engine._state.schema import empty_state

# A prior cycle that measured File health at 40% over 400 checks.  Its
# detectors are absent from this scan's potentials, so it is carried forward.
_PRIOR_FILE_HEALTH = {
    "score": 40.0,
    "strict": 40.0,
    "verified_strict_score": 40.0,
    "checks": 400,
    "failing": 240,
    "tier": 1,
    "detectors": {
        "structural": {
            "potential": 400,
            "pass_rate": 0.4,
            "failing": 240,
            "weighted_failures": 240.0,
        }
    },
}


def _state_with_carried_file_health() -> dict:
    state = empty_state()
    state["potentials"] = {"python": {"unused": 400}}
    state["dimension_scores"] = {"File health": dict(_PRIOR_FILE_HEALTH)}
    issues = {
        "unused_1": {
            "detector": "unused",
            "status": "open",
            "confidence": "high",
            "file": "a.py",
            "zone": "production",
            "tier": 2,
        }
    }
    _update_objective_health(state, issues)
    return state


def _entry(breakdown: dict, name: str) -> dict:
    matches = [entry for entry in breakdown["entries"] if entry["name"] == name]
    assert len(matches) == 1, f"{name!r} appears {len(matches)} times in the breakdown"
    return matches[0]


def test_breakdown_entry_marks_carried_like_dimension_scores():
    state = _state_with_carried_file_health()

    breakdown = compute_health_breakdown(state["dimension_scores"])
    carried = state["dimension_scores"]["File health"]
    entry = _entry(breakdown, "File health")
    measured = _entry(breakdown, "Code quality")

    # The entry tells the same story the dimension payload tells.
    assert carried["carried_forward"] is True
    assert carried["status"] == "carried_forward"
    assert entry["carried_forward"] is True
    assert entry["status"] == "carried_forward"
    # The mark is disclosure, not a discount: the weight is untouched.
    assert entry["effective_weight"] == 2.0
    # A measured row is plainly not carried — the same pair, negated.
    assert "carried_forward" not in state["dimension_scores"]["Code quality"]
    assert measured["carried_forward"] is False
    assert "status" not in measured


def test_status_json_fields_agree_on_which_dimensions_were_measured():
    """The real ``status --json`` payload must not contradict itself."""
    from amussis.app.commands.status.cmd import _status_json_payload
    from amussis.engine.planning.scorecard_projection import (
        scorecard_dimensions_payload,
    )
    from amussis.state_scoring import suppression_metrics

    state = _state_with_carried_file_health()
    dim_scores = state["dimension_scores"]
    scorecard = scorecard_dimensions_payload(state, dim_scores=dim_scores)
    payload = _status_json_payload(
        state,
        state.get("stats", {}),
        dim_scores,
        scorecard,
        [row for row in scorecard if row.get("subjective")],
        suppression_metrics(state),
    )

    entries = {entry["name"]: entry for entry in payload["score_breakdown"]["entries"]}
    for name, dim in payload["dimension_scores"].items():
        entry = entries[name]
        if dim.get("carried_forward"):
            assert entry["carried_forward"] is True, name
            assert entry["status"] == "carried_forward", name
        else:
            assert entry["carried_forward"] is False, name
            assert "status" not in entry, name


def test_carried_mark_survives_the_strict_channel():
    """``compute_score_impact`` consumers read ``score_key="strict"``; the mark
    must not depend on which score channel is summed."""
    state = _state_with_carried_file_health()

    strict = compute_health_breakdown(state["dimension_scores"], score_key="strict")
    entry = _entry(strict, "File health")

    assert entry["carried_forward"] is True
    assert entry["status"] == "carried_forward"


def test_a_half_marked_payload_still_discloses():
    """The writer emits boolean and token together; a sparse legacy payload
    that kept only one of the pair must still read as carried."""
    dims = {
        "Token only": {
            "score": 40.0,
            "status": "carried_forward",
            "checks": 400,
            "detectors": {"structural": {"potential": 400}},
        },
        "Boolean only": {
            "score": 50.0,
            "carried_forward": True,
            "checks": 300,
            "detectors": {"structural": {"potential": 300}},
        },
    }

    breakdown = compute_health_breakdown(dims)
    for name in dims:
        entry = _entry(breakdown, name)
        assert entry["carried_forward"] is True, name
        assert entry["status"] == "carried_forward", name


def test_a_marked_subjective_payload_stays_marked():
    """Subjective dimensions are not carried today, but if a persisted
    subjective payload claims carry, the entry must not launder it back to
    fresh — the entry follows the payload, whichever pool it lands in."""
    dims = {
        "naming_quality": {
            "score": 30.0,
            "carried_forward": True,
            "detectors": {"subjective_assessment": {"potential": 20}},
        }
    }

    entry = _entry(compute_health_breakdown(dims), "naming_quality")

    assert entry["pool"] == "subjective"
    assert entry["carried_forward"] is True
    assert entry["status"] == "carried_forward"
