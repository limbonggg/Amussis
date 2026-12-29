"""Subjective-score helpers for the `next` command."""

from __future__ import annotations

from typing import Any

from amussis.base.coercions import coerce_count
from amussis.base.config import DEFAULT_TARGET_STRICT_SCORE
from amussis.intelligence.review.assessment_integrity import (
    iter_strict_subjective_entries,
)

from .render_support import scorecard_subjective


def _low_subjective_dimensions(
    state: dict,
    dim_scores: dict,
    *,
    threshold: float = DEFAULT_TARGET_STRICT_SCORE,
) -> list[tuple[str, float, int | None]]:
    """Return assessed scorecard-subjective entries below the threshold."""
    low: list[tuple[str, float, int | None]] = []
    entries = scorecard_subjective(state, dim_scores)
    for entry, strict_val in iter_strict_subjective_entries(entries):
        if strict_val < threshold:
            low.append(
                (
                    str(entry.get("name", "Subjective")),
                    strict_val,
                    coerce_count(entry.get("failing")),
                )
            )
    low.sort(key=lambda item: item[1])
    return low


__all__ = ["_low_subjective_dimensions"]
