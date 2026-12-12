"""Read helpers for per-issue plan override annotations (contracts layer).

Pure readers over the persisted ``overrides`` mapping: no `_plan`
imports, so queue code reads annotations through the contracts port
instead of reaching across the plan facade boundary. The former
`_plan.annotations` home is gone; this module is the single
door.
"""

from __future__ import annotations

from typing import Any
from amussis.engine.contracts.plan_types import PlanModel
from amussis.base.coercions import coerce_mapping


def get_issue_override(plan: PlanModel, issue_id: str) -> dict[str, Any]:
    """Return override payload for an issue ID or an empty mapping."""
    overrides = coerce_mapping(plan.get("overrides"))
    payload = overrides.get(issue_id, {})
    if isinstance(payload, dict):
        return payload
    return {}


def get_issue_description(plan: PlanModel, issue_id: str) -> str | None:
    """Return per-issue plan description if one is set."""
    value = get_issue_override(plan, issue_id).get("description")
    return value if isinstance(value, str) else None


def get_issue_note(plan: PlanModel, issue_id: str) -> str | None:
    """Return per-issue plan note if one is set."""
    value = get_issue_override(plan, issue_id).get("note")
    return value if isinstance(value, str) else None


def annotation_counts(plan: PlanModel) -> tuple[int, int]:
    """Return counts of non-empty descriptions and notes in overrides."""
    overrides = coerce_mapping(plan.get("overrides"))
    described = 0
    noted = 0
    for payload in overrides.values():
        if not isinstance(payload, dict):
            continue
        if payload.get("description"):
            described += 1
        if payload.get("note"):
            noted += 1
    return described, noted


__all__ = [
    "annotation_counts",
    "get_issue_description",
    "get_issue_note",
    "get_issue_override",
]
