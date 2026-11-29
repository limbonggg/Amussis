"""Scoring helpers for work-item work orders."""

from __future__ import annotations

from amussis.base.coercions import coerce_mapping
from amussis.base.scoring_constants import (
    CONFIDENCE_WEIGHTS,
    HOLISTIC_MULTIPLIER,
)


def issue_weight(issue: dict) -> tuple[float, float, str]:
    """Compute (weight, impact_pts, work_item_id) for a tracked work item."""
    confidence = issue.get("confidence", "low")
    is_holistic = coerce_mapping(issue.get("detail")).get("holistic", False)

    weight = CONFIDENCE_WEIGHTS.get(confidence, 0.3)
    if is_holistic:
        weight *= HOLISTIC_MULTIPLIER

    return weight, weight, issue.get("id", "")
