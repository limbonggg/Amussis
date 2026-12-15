"""Unified-plan seed and v6-to-v7 migration for the state schema."""

from __future__ import annotations

from typing import Any

from amussis.engine.contracts.plan_types import PlanModel


def empty_plan_seed() -> PlanModel:
    """Return a fresh plan payload without importing the plan package eagerly."""
    from amussis.engine.plan_state import empty_plan

    return empty_plan()


def migrate_v6_to_v7(state: dict[str, Any]) -> None:
    """Seed the unified plan sub-document on a v6 state payload."""
    if not isinstance(state.get("plan"), dict):
        state["plan"] = empty_plan_seed()
