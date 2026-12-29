"""Shared state builders for subjective dimension policy tests."""

from __future__ import annotations

from amussis.tests._state_fixtures import (
    dimension_score,
    stale_dimension_records,
)


def dimension_state(
    *,
    dim_scores: dict[str, dict],
    assessments: dict[str, dict] | None = None,
    scan_count: int = 5,
) -> dict:
    state: dict = {
        "work_items": {},
        "issues": {},
        "scan_count": scan_count,
        "dimension_scores": dim_scores,
    }
    if assessments is not None:
        state["subjective_assessments"] = assessments
    return state


def stale_dimension_state(*dim_keys: str, score: float = 50.0) -> dict:
    dim_scores, assessments = stale_dimension_records(dim_keys, score=score)
    return dimension_state(dim_scores=dim_scores, assessments=assessments)


def scored_dimension_state(*dim_keys: str, score: float = 80.0) -> dict:
    dim_scores: dict = {}
    assessments: dict = {}
    for dim_key in dim_keys:
        dim_scores[dim_key] = dimension_score(
            dim_key, score=score, placeholder=False
        )
        assessments[dim_key] = {"score": score}
    return dimension_state(dim_scores=dim_scores, assessments=assessments)


def unscored_assessment_state(
    *dim_keys: str, source: str | None = None
) -> dict:
    dim_scores: dict = {}
    assessments: dict = {}
    for dim_key in dim_keys:
        dim_scores[dim_key] = dimension_score(dim_key, score=0, placeholder=True)
        assessment: dict = {"score": 0.0}
        if source is not None:
            assessment["source"] = source
        assessment["placeholder"] = True
        assessments[dim_key] = assessment
    return dimension_state(
        dim_scores=dim_scores,
        assessments=assessments,
        scan_count=1,
    )


def unscored_dim_score_only_state(*dim_keys: str) -> dict:
    dim_scores = {
        dim_key: dimension_score(dim_key, score=0, placeholder=True)
        for dim_key in dim_keys
    }
    return dimension_state(dim_scores=dim_scores, scan_count=1)
