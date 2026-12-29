"""Persisted refresh-state lifecycle markers for the plan document.

Owns the ``refresh_state`` keys: coarse plan/execute mode and the
postflight/subjective-review scan markers. Derived display phases live in
:mod:`amussis.engine._plan.lifecycle`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Literal, cast

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.engine._plan.schema.constants import SYNTHETIC_PREFIXES
from amussis.engine.contracts.issues import counts_toward_objective_backlog
from amussis.engine.contracts.plan_types import PlanModel, RefreshState
from amussis.engine.contracts.state_reads import StateModel, work_items_of
from amussis.engine._plan.schema import ensure_plan_defaults


_POSTFLIGHT_SCAN_KEY: Literal["postflight_scan_completed_at_scan_count"] = (
    "postflight_scan_completed_at_scan_count"
)
_SUBJECTIVE_REVIEW_KEY: Literal["subjective_review_completed_at_scan_count"] = (
    "subjective_review_completed_at_scan_count"
)
_LIFECYCLE_PHASE_KEY: Literal["lifecycle_phase"] = "lifecycle_phase"


_VALID_PHASES = frozenset({"plan", "execute"})

_LEGACY_PHASE_TO_MODE: dict[str, str] = {
    "review_initial": "plan",
    "assessment_postflight": "plan",
    "review_postflight": "plan",
    "workflow_postflight": "plan",
    "triage_postflight": "plan",
    "execute": "execute",
    "scan": "plan",
    "review": "plan",
    "workflow": "plan",
    "triage": "plan",
}


def _raw_refresh_state(plan: PlanModel | Mapping[str, Any]) -> object:
    return cast(dict[str, Any], plan).get("refresh_state")


def _refresh_state(plan: PlanModel) -> RefreshState:
    ensure_plan_defaults(plan)
    refresh_state = _raw_refresh_state(plan)
    if not isinstance(refresh_state, dict):
        refresh_state = cast(RefreshState, {})
        plan["refresh_state"] = refresh_state
    return cast(RefreshState, refresh_state)


def _is_real_queue_issue(issue_id: str) -> bool:
    return not any(str(issue_id).startswith(prefix) for prefix in SYNTHETIC_PREFIXES)


def _real_issue_ids(issue_ids: Iterable[str]) -> list[str]:
    return [
        issue_id for issue_id in issue_ids if _is_real_queue_issue(str(issue_id))
    ]


def _real_issue_ids_touch_objective(
    real_issue_ids: list[str], issues: Mapping[str, Any]
) -> bool:
    objective_seen = False
    for issue_id in real_issue_ids:
        issue = issues.get(issue_id)
        if not isinstance(issue, dict):
            return True
        if counts_toward_objective_backlog(issue):
            objective_seen = True
    return objective_seen


def _touches_objective_issue(
    *,
    issue_ids: Iterable[str] | None,
    state: StateModel | None,
) -> bool:
    if issue_ids is None:
        return True

    real_issue_ids = _real_issue_ids(issue_ids)
    if not real_issue_ids:
        return False
    if not isinstance(state, dict):
        return True

    issues = work_items_of(state) or coerce_mapping(state.get("issues"))
    return _real_issue_ids_touch_objective(real_issue_ids, issues)


def _has_plan_work(plan: PlanModel | Mapping[str, Any]) -> bool:
    queue_order = coerce_sequence(plan["queue_order"])
    return any(
        isinstance(item_id, str)
        and (item_id.startswith("workflow::") or item_id.startswith("triage::"))
        for item_id in queue_order
    )


def _effective_legacy_mode(
    plan: PlanModel | Mapping[str, Any], migrated: str
) -> str:
    if migrated == "plan" and plan["plan_start_scores"] and not _has_plan_work(plan):
        return "execute"
    return migrated


def migrate_legacy_phase(plan: PlanModel | Mapping[str, Any]) -> bool:
    """Normalize legacy persisted lifecycle values in-place once per load."""
    refresh_state = _raw_refresh_state(plan)
    if not isinstance(refresh_state, dict):
        return False

    phase = refresh_state.get(_LIFECYCLE_PHASE_KEY)
    if not isinstance(phase, str):
        return False
    if phase in _VALID_PHASES:
        return False

    migrated = _LEGACY_PHASE_TO_MODE.get(phase)
    if migrated is None:
        return False
    migrated = _effective_legacy_mode(plan, migrated)

    refresh_state[_LIFECYCLE_PHASE_KEY] = migrated
    return True


def current_lifecycle_phase(plan: PlanModel) -> str:
    """Return the persisted lifecycle mode: ``"plan"`` or ``"execute"``.

    Pure reader. Legacy migration is handled by ``migrate_legacy_phase()`` at
    plan-load time.
    """
    refresh_state = plan.get("refresh_state")
    phase = refresh_state.get(_LIFECYCLE_PHASE_KEY) if isinstance(refresh_state, dict) else None
    if isinstance(phase, str) and phase in _VALID_PHASES:
        return phase
    if postflight_scan_pending(plan):
        return "plan"
    if plan.get("plan_start_scores"):
        return "execute"
    return "execute"


def _set_lifecycle_phase(plan: PlanModel, phase: str) -> bool:
    """Persist the current queue lifecycle mode (``"plan"`` or ``"execute"``)."""
    if phase not in _VALID_PHASES:
        raise ValueError(f"Unsupported lifecycle phase: {phase}")
    refresh_state = _refresh_state(plan)
    if refresh_state.get(_LIFECYCLE_PHASE_KEY) == phase:
        return False
    refresh_state[_LIFECYCLE_PHASE_KEY] = phase
    return True


def postflight_scan_pending(plan: PlanModel) -> bool:
    """Return True when the current empty-queue boundary still needs a scan."""
    refresh_state = _raw_refresh_state(plan)
    if not isinstance(refresh_state, dict):
        return True
    return not isinstance(refresh_state.get(_POSTFLIGHT_SCAN_KEY), int)


def _normalized_scan_count(scan_count: int | None) -> int:
    try:
        return int(scan_count or 0)
    except (TypeError, ValueError):
        return 0


def mark_postflight_scan_completed(
    plan: PlanModel,
    *,
    scan_count: int | None,
) -> bool:
    """Record that the scan stage completed for the current refresh cycle."""
    refresh_state = _refresh_state(plan)
    normalized_scan_count = _normalized_scan_count(scan_count)
    if refresh_state.get(_POSTFLIGHT_SCAN_KEY) == normalized_scan_count:
        return False
    refresh_state[_POSTFLIGHT_SCAN_KEY] = normalized_scan_count
    return True


def subjective_review_completed_for_scan(
    plan: PlanModel,
    *,
    scan_count: int | None,
) -> bool:
    """Return True when postflight subjective review finished for *scan_count*."""
    normalized_scan_count = _normalized_scan_count(scan_count)
    refresh_state = _raw_refresh_state(plan)
    if not isinstance(refresh_state, dict):
        return False
    return refresh_state.get(_SUBJECTIVE_REVIEW_KEY) == normalized_scan_count


def mark_subjective_review_completed(
    plan: PlanModel,
    *,
    scan_count: int | None,
) -> bool:
    """Record that subjective review completed for the current postflight scan."""
    refresh_state = _refresh_state(plan)
    normalized_scan_count = _normalized_scan_count(scan_count)
    if refresh_state.get(_SUBJECTIVE_REVIEW_KEY) == normalized_scan_count:
        return False
    refresh_state[_SUBJECTIVE_REVIEW_KEY] = normalized_scan_count
    return True


def carry_forward_subjective_review(
    plan: PlanModel,
    *,
    old_postflight_scan_count: int | None,
    new_scan_count: int | None,
) -> bool:
    """Promote the review marker only when it belongs to the replaced cycle."""
    refresh_state = _raw_refresh_state(plan)
    if not isinstance(refresh_state, dict):
        return False
    if _SUBJECTIVE_REVIEW_KEY not in refresh_state:
        return False
    marker = refresh_state.get(_SUBJECTIVE_REVIEW_KEY)
    normalized_old_postflight = _normalized_scan_count(old_postflight_scan_count)
    if marker != normalized_old_postflight:
        return False
    normalized_new_scan_count = _normalized_scan_count(new_scan_count)
    if marker == normalized_new_scan_count:
        return False
    refresh_state[_SUBJECTIVE_REVIEW_KEY] = normalized_new_scan_count
    return True


def invalidate_postflight_scan(
    plan: PlanModel,
    *,
    issue_ids: Iterable[str] | None = None,
    state: StateModel | None = None,
) -> bool:
    """Require a fresh scan after queue-changing work on objective issues."""
    if not _touches_objective_issue(issue_ids=issue_ids, state=state):
        return False
    refresh_state = _refresh_state(plan)
    if _POSTFLIGHT_SCAN_KEY not in refresh_state:
        return False
    refresh_state.pop(_POSTFLIGHT_SCAN_KEY, None)
    return True



__all__ = [
    "_LIFECYCLE_PHASE_KEY",
    "_POSTFLIGHT_SCAN_KEY",
    "_SUBJECTIVE_REVIEW_KEY",
    "_VALID_PHASES",
    "_raw_refresh_state",
    "_refresh_state",
    "_set_lifecycle_phase",
    "_touches_objective_issue",
    "carry_forward_subjective_review",
    "current_lifecycle_phase",
    "invalidate_postflight_scan",
    "mark_postflight_scan_completed",
    "mark_subjective_review_completed",
    "migrate_legacy_phase",
    "postflight_scan_pending",
    "subjective_review_completed_for_scan",
]
