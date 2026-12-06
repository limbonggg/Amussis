"""Score/value accessor helpers for state schema payloads."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from pathlib import Path
from typing import Any, NamedTuple

from amussis.base.coercions import coerce_percent


class ScoreSnapshot(NamedTuple):
    """All four canonical scores from a single state dict."""

    overall: float | None
    objective: float | None
    strict: float | None
    verified: float | None


def json_default(obj: Any) -> Any:
    """JSON serializer fallback for known non-JSON-native state values."""
    if isinstance(obj, set):
        return sorted(obj)
    if isinstance(obj, Path):
        return str(obj).replace("\\", "/")
    if hasattr(obj, "isoformat"):
        return obj.isoformat()
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return dataclasses.asdict(obj)
    raise TypeError(
        f"Object of type {type(obj).__name__} is not JSON serializable: {obj!r}"
    )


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
