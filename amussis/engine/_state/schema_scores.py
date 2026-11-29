"""Score/value accessor helpers for state schema payloads."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

from amussis.base.coercions import coerce_percent


def json_default(obj: Any) -> Any:
    """JSON serializer fallback for known non-JSON-native state values."""
    if isinstance(obj, set):
        return sorted(obj)
    if isinstance(obj, Path):
        return str(obj).replace("\\", "/")
    if hasattr(obj, "isoformat"):
        return obj.isoformat()
    # Defensive: dataclass instances (e.g. EcosystemFrameworkDetection) can leak
    # into review_cache via shared dict references. Convert to plain dict and let
    # json.dumps recurse naturally, hitting the Path handler for any Path fields.
    # Bug reported by @0-CYBERDYNE-SYSTEMS-0 in PR #486.
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return dataclasses.asdict(obj)
    raise TypeError(
        f"Object of type {type(obj).__name__} is not JSON serializable: {obj!r}"
    )


# Every accessor below is a stored aggregate score, so it is read as a
# percentage: outside the documented 0-100 domain the field is corrupt, and the
# header printing ``overall 500.0/100`` is a claim the contract forbids. Returning
# ``None`` routes it to the existing "scores unavailable" path, the same one a
# null or string value already takes.
def get_overall_score(state: dict[str, Any]) -> float | None:
    return coerce_percent(state.get("overall_score"))


def get_objective_score(state: dict[str, Any]) -> float | None:
    return coerce_percent(state.get("objective_score"))


def get_strict_score(state: dict[str, Any]) -> float | None:
    return coerce_percent(state.get("strict_score"))


def get_verified_strict_score(state: dict[str, Any]) -> float | None:
    return coerce_percent(state.get("verified_strict_score"))


__all__ = [
    "get_objective_score",
    "get_overall_score",
    "get_strict_score",
    "get_verified_strict_score",
    "json_default",
]
