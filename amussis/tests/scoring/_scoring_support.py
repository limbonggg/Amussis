"""Shared state builders and fixtures for scoring contract tests."""

from __future__ import annotations

import copy

from amussis.engine._scoring.state_integration import (
    _update_objective_health,
    recompute_stats,
)
from amussis.engine._state.schema import empty_state

DETECTOR = "unused"
DIMENSION = "Code quality"

PRIOR_FILE_HEALTH = {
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

PRIOR_FILE_HEALTH_MINIMAL = {
    "score": 40.0,
    "strict": 40.0,
    "verified_strict_score": 40.0,
    "checks": 400,
    "failing": 240,
    "tier": 1,
    "detectors": {"structural": {"potential": 400}},
}

PRIOR_FILE_HEALTH_STRICT = {
    "score": 40.0,
    "strict": 30.0,
    "verified_strict_score": 25.0,
    "checks": 400,
    "failing": 240,
    "tier": 1,
    "detectors": {"structural": {"potential": 400}},
}

OPEN_ISSUE = {
    "unused_1": {
        "id": "unused_1",
        "detector": "unused",
        "status": "open",
        "confidence": "high",
        "file": "a.py",
        "zone": "production",
        "tier": 2,
    }
}


def status_state(*statuses: str, potential: int) -> dict:
    state = {
        "work_items": {
            f"i{index}": {
                "id": f"i{index}",
                "file": "a.py",
                "tier": 3,
                "status": status,
                "detector": DETECTOR,
                "confidence": "high",
                "summary": "finding",
                "zone": "production",
            }
            for index, status in enumerate(statuses)
        },
        "potentials": {"python": {DETECTOR: potential}},
        "lang": "python",
    }
    recompute_stats(state)
    return state


_OMITTED_POTENTIALS = object()


def state_with_prior_file_health(
    potentials=_OMITTED_POTENTIALS,
    *,
    prior_health: dict | None = None,
) -> dict:
    state = empty_state()
    state["potentials"] = (
        {"python": {"unused": 400}}
        if potentials is _OMITTED_POTENTIALS
        else potentials
    )
    state["dimension_scores"] = {
        "File health": copy.deepcopy(
            prior_health if prior_health is not None else PRIOR_FILE_HEALTH
        )
    }
    return state


def open_unused_issue() -> dict:
    return {
        "unused_1": {
            "detector": "unused",
            "status": "open",
            "confidence": "high",
            "file": "a.py",
            "zone": "production",
            "tier": 2,
        }
    }


def carried_file_health_state() -> dict:
    state = state_with_prior_file_health()
    _update_objective_health(state, open_unused_issue())
    return state


def entry(breakdown: dict, name: str) -> dict:
    matches = [item for item in breakdown["entries"] if item["name"] == name]
    assert len(matches) == 1, f"{name!r} appears {len(matches)} times in the breakdown"
    return matches[0]


def assert_carried_file_health(state: dict, *, score: float = 40.0) -> dict:
    carried = state["dimension_scores"]["File health"]
    assert carried["carried_forward"] is True
    assert carried["status"] == "carried_forward"
    assert carried["score"] == score
    return carried


def assert_empty_scores_read_perfect(state: dict) -> None:
    assert state["dimension_scores"] == {}
    assert state["overall_score"] == 100.0
    assert state["objective_score"] == 100.0
    assert state["strict_score"] == 100.0
    assert state["verified_strict_score"] == 100.0


def legacy_verified_dims() -> dict:
    return {
        "File health": {
            "score": 100.0,
            "strict": 40.0,
            "checks": 400,
            "detectors": {"structural": {"potential": 400}},
        }
    }
