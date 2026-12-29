"""Shared score payload assembly for plan and next queue renderers."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from amussis.base.coercions import coerce_mapping
from amussis.engine.scorecard.projection import scorecard_dimensions_payload
from amussis.state_scoring import measured_score_snapshot


def apply_score_payload(
    payload: dict[str, Any],
    state: dict[str, Any],
    score_snapshot_fn: Callable[[dict[str, Any]], Any] | None = None,
    dimensions_fn: Callable[..., list[dict[str, Any]]] | None = None,
) -> None:
    """Attach measured scores and dimension rows to a queue payload."""
    resolve_snapshot = score_snapshot_fn or measured_score_snapshot
    resolve_dimensions = dimensions_fn or scorecard_dimensions_payload
    scores = resolve_snapshot(state)
    payload["overall_score"] = getattr(
        scores, "overall", state.get("overall_score")
    )
    payload["objective_score"] = getattr(
        scores, "objective", state.get("objective_score")
    )
    payload["strict_score"] = getattr(
        scores, "strict", state.get("strict_score")
    )
    payload["scorecard_dimensions"] = resolve_dimensions(
        state,
        dim_scores=coerce_mapping(state.get("dimension_scores")),
    )
    payload["subjective_measures"] = [
        row for row in payload["scorecard_dimensions"] if row.get("subjective")
    ]
