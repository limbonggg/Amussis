"""Review-coverage helpers for triage planning (owner module).

The coverage/snapshot readers live in :mod:`snapshot`; this module owns the
thin state-relative wrappers that subtract protection and the frozen-scope
metadata mutators used at triage completion.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from amussis.engine._plan.triage.plan_state_access import ensure_triage_meta
from amussis.engine._plan.policy.stale import open_review_ids, triage_open_review_ids
from amussis.engine._plan.triage.protection import protected_review_issue_ids
from amussis.engine.contracts.state_types import StateModel
from amussis.engine.contracts.plan_types import PlanModel

from .snapshot import undispositioned_triage_issue_ids

_ACTIVE_TRIAGE_ISSUE_IDS_KEY = "active_triage_issue_ids"
_UNDISPOSITIONED_TRIAGE_ISSUES_KEY = "undispositioned_issue_ids"
_UNDISPOSITIONED_TRIAGE_COUNT_KEY = "undispositioned_issue_count"


def open_review_ids_from_state(state: StateModel | Mapping[str, Any]) -> set[str]:
    """Return open review IDs from the current state snapshot."""
    return open_review_ids(state)


def triage_open_review_ids_from_state(
    plan: PlanModel, state: StateModel | Mapping[str, Any]
) -> set[str]:
    """Return live review IDs that remain in automated triage scope."""
    return open_review_ids_from_state(state) - protected_review_issue_ids(plan)


def has_open_review_issues(
    *,
    state: StateModel | dict | None,
    plan: PlanModel | None = None,
) -> bool:
    """Return True when any review issues remain eligible for triage work."""
    state_data = cast(StateModel, state or {})
    if plan is None:
        return bool(open_review_ids_from_state(state_data))
    return bool(triage_open_review_ids(plan, state_data))


def clear_active_triage_issue_tracking(meta: dict[str, object]) -> None:
    """Clear frozen triage coverage metadata after successful completion."""
    meta.pop(_ACTIVE_TRIAGE_ISSUE_IDS_KEY, None)
    meta.pop(_UNDISPOSITIONED_TRIAGE_ISSUES_KEY, None)
    meta.pop(_UNDISPOSITIONED_TRIAGE_COUNT_KEY, None)


def sync_undispositioned_triage_meta(
    plan: PlanModel,
    state: StateModel | None = None,
) -> list[str]:
    """Persist the current undispositioned triage issue set for recovery UX."""
    meta = ensure_triage_meta(plan)
    meta_view = cast(dict[str, Any], meta)
    missing = undispositioned_triage_issue_ids(plan, state)
    if missing:
        meta_view[_UNDISPOSITIONED_TRIAGE_ISSUES_KEY] = missing
        meta_view[_UNDISPOSITIONED_TRIAGE_COUNT_KEY] = len(missing)
    else:
        meta_view.pop(_UNDISPOSITIONED_TRIAGE_ISSUES_KEY, None)
        meta_view.pop(_UNDISPOSITIONED_TRIAGE_COUNT_KEY, None)
    return missing


__all__ = [
    "clear_active_triage_issue_tracking",
    "has_open_review_issues",
    "open_review_ids_from_state",
    "sync_undispositioned_triage_meta",
    "triage_open_review_ids_from_state",
]
