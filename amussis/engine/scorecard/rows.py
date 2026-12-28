"""Scorecard dimension row helpers for the engine/scorecard layer.

Provides ``scorecard_dimension_rows`` without importing app-layer modules.
App-layer scorecard renderers import this to keep dependency direction clean.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from amussis.base.coercions import coerce_mapping
from amussis.engine._scoring.policy.core import DIMENSIONS
from .dimensions import (
    prepare_scorecard_dimensions,
)


def _projected_scorecard_state(
    state: Mapping[str, Any], dim_scores: dict | None
) -> tuple[dict, dict]:
    if dim_scores is None:
        resolved = (
            coerce_mapping(state.get("dimension_scores"))
            if isinstance(state, dict)
            else {}
        )
        projected = dict(state)
    else:
        resolved = dim_scores
        projected = dict(state)
        projected["dimension_scores"] = dim_scores
    return resolved, projected


def _fallback_dimension_rows(fallback_dim_scores: dict) -> list[tuple[str, dict]]:
    mechanical_names = [dimension.name for dimension in DIMENSIONS]
    fallback_rows: list[tuple[str, dict]] = []
    for name in mechanical_names:
        data = fallback_dim_scores.get(name)
        if isinstance(data, dict):
            fallback_rows.append((name, data))
    fallback_rows.extend(
        sorted(
            [
                (name, data)
                for name, data in fallback_dim_scores.items()
                if name not in mechanical_names and isinstance(data, dict)
            ],
            key=lambda item: item[0].lower(),
        )
    )
    return fallback_rows


def scorecard_dimension_rows(
    state: Mapping[str, Any],
    *,
    dim_scores: dict | None = None,
) -> list[tuple[str, dict]]:
    """Return scorecard rows using canonical dimension ordering.

    Uses shared engine-level scorecard projection, then falls back to a simple
    mechanical-dimension listing when no rows are projected.
    """
    resolved_scores, projected_state = _projected_scorecard_state(state, dim_scores)
    rows = prepare_scorecard_dimensions(projected_state)
    if rows:
        return rows
    return _fallback_dimension_rows(resolved_scores or {})
