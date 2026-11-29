"""Subjective-score helpers for the `next` command."""

from __future__ import annotations

from typing import Any

from amussis.base.coercions import coerce_count, coerce_percent
from amussis.base.config import DEFAULT_TARGET_STRICT_SCORE

from .render_support import scorecard_subjective as _scorecard_subjective_impl


def _scorecard_subjective(state: dict, dim_scores: dict) -> list[dict[str, Any]]:
    """Return scorecard-aligned subjective entries for current dimension scores."""
    return _scorecard_subjective_impl(state, dim_scores)


def _low_subjective_dimensions(
    state: dict,
    dim_scores: dict,
    *,
    threshold: float = DEFAULT_TARGET_STRICT_SCORE,
) -> list[tuple[str, float, int | None]]:
    """Return assessed scorecard-subjective entries below the threshold."""
    low: list[tuple[str, float, int | None]] = []
    for entry in _scorecard_subjective(state, dim_scores):
        if entry.get("placeholder"):
            continue
        # Absent and corrupt are different questions. An *absent* ``strict``
        # takes the stored convention (the lenient score), exactly as the
        # projection does; a present-but-corrupt one projects as ``None`` and is
        # skipped, because ranking it would either borrow the lenient score
        # (raising a channel that must never exceed it) or fabricate a number.
        strict_raw = entry["strict"] if "strict" in entry else entry.get("score")
        strict_val = coerce_percent(strict_raw)
        if strict_val is None:
            continue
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


__all__ = ["_low_subjective_dimensions", "_scorecard_subjective"]
