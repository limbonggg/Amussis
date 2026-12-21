"""Score/value accessor helpers for state schema payloads."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, NamedTuple

from amussis.base.coercions import coerce_percent, json_default


class ScoreSnapshot(NamedTuple):
    """All four canonical scores from a single state dict."""

    overall: float | None
    objective: float | None
    strict: float | None
    verified: float | None


def get_overall_score(state: Mapping[str, Any]) -> float | None:
    return coerce_percent(state.get("overall_score"))


def get_objective_score(state: Mapping[str, Any]) -> float | None:
    return coerce_percent(state.get("objective_score"))


def get_strict_score(state: Mapping[str, Any]) -> float | None:
    return coerce_percent(state.get("strict_score"))


def get_verified_strict_score(state: Mapping[str, Any]) -> float | None:
    return coerce_percent(state.get("verified_strict_score"))


__all__ = [
    "ScoreSnapshot",
    "get_objective_score",
    "get_overall_score",
    "get_strict_score",
    "get_verified_strict_score",
    "json_default",
]
