"""Shared subjective-assessment integrity helpers for review import flows."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from typing import Any

from amussis.base.coercions import coerce_percent

DimensionScoreRow = dict[str, Any]
SubjectiveAtTargetFn = Callable[..., list[DimensionScoreRow]]


def iter_strict_subjective_entries(
    entries: Iterable[dict[str, Any]],
) -> Iterator[tuple[dict[str, Any], float]]:
    """Yield non-placeholder entries paired with their strict percentage."""
    for entry in entries:
        if entry.get("placeholder"):
            continue
        strict_raw = entry["strict"] if "strict" in entry else entry.get("score")
        strict_val = coerce_percent(strict_raw)
        if strict_val is not None:
            yield entry, strict_val


def subjective_at_target_dimensions(
    state_or_dim_scores: dict[str, Any],
    dim_scores: dict[str, Any] | None = None,
    *,
    target: float,
    scorecard_subjective_entries_fn,
    matches_target_score_fn,
) -> list[dict[str, Any]]:
    """Return scorecard-aligned subjective rows that sit on the target threshold."""
    state = state_or_dim_scores
    if dim_scores is None:
        dim_scores = state_or_dim_scores
        state = {"dimension_scores": dim_scores}

    rows: list[dict[str, Any]] = []
    entries = scorecard_subjective_entries_fn(state, dim_scores=dim_scores)
    for entry, strict_val in iter_strict_subjective_entries(entries):
        if matches_target_score_fn(strict_val, target):
            rows.append(
                {
                    "name": str(entry.get("name", "Subjective")),
                    "score": strict_val,
                    "cli_keys": list(entry.get("cli_keys", [])),
                }
            )
    rows.sort(key=lambda item: item["name"].lower())
    return rows


def bind_scorecard_subjective_at_target(
    *,
    reporting_dimensions_mod,
    subjective_integrity_mod,
) -> SubjectiveAtTargetFn:
    """Bind scorecard-specific dependencies once for import/output call sites."""
    return lambda state_or_dim_scores, dim_scores=None, *, target: (
        subjective_at_target_dimensions(
            state_or_dim_scores,
            dim_scores,
            target=target,
            scorecard_subjective_entries_fn=reporting_dimensions_mod.scorecard_subjective_entries,
            matches_target_score_fn=subjective_integrity_mod.matches_target_score,
        )
    )


__all__ = [
    "bind_scorecard_subjective_at_target",
    "iter_strict_subjective_entries",
    "subjective_at_target_dimensions",
]
