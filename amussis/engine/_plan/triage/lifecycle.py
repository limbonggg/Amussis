"""Engine-owned triage lifecycle helpers.

These helpers mutate plan queue and triage metadata without depending on app
command modules so reconcile can own postflight triage kickoff.
"""

from __future__ import annotations

from typing import Any, cast

from amussis.engine._plan.schema.constants import (
    TRIAGE_IDS,
    TRIAGE_STAGE_IDS,
    normalize_queue_workflow_and_triage_prefix,
)
from amussis.engine._plan.triage.plan_state_access import (
    ensure_queue_order,
    ensure_skipped_map,
    ensure_triage_meta,
)
from amussis.engine._plan.triage.protection import clear_protected_triage_artifacts
from amussis.engine._plan.triage.snapshot import coverage_open_ids
from amussis.engine.contracts.state_types import StateModel
from amussis.engine.contracts.plan_types import PlanModel

_ACTIVE_TRIAGE_ISSUE_IDS_KEY = "active_triage_issue_ids"
_UNDISPOSITIONED_TRIAGE_ISSUES_KEY = "undispositioned_issue_ids"
_UNDISPOSITIONED_TRIAGE_COUNT_KEY = "undispositioned_issue_count"


def has_triage_in_queue(plan: PlanModel) -> bool:
    """Return True when any triage stage IDs are currently queued."""
    order = set(ensure_queue_order(plan))
    return bool(order & TRIAGE_IDS)


def clear_triage_stage_skips(plan: PlanModel) -> None:
    """Remove skipped markers for triage stages before reinjection."""
    skipped = ensure_skipped_map(plan)
    for sid in TRIAGE_STAGE_IDS:
        skipped.pop(sid, None)


def inject_triage_stages(plan: PlanModel) -> list[str]:
    """Inject the canonical triage stage IDs at the queue front.

    Returns the stage IDs that were newly inserted.
    """
    order = ensure_queue_order(plan)
    injected = [sid for sid in TRIAGE_STAGE_IDS if sid not in order]
    clear_triage_stage_skips(plan)
    remaining = [issue_id for issue_id in order if issue_id not in TRIAGE_IDS]
    order[:] = [*remaining, *TRIAGE_STAGE_IDS]
    normalize_queue_workflow_and_triage_prefix(order)
    return injected


def ensure_active_triage_issue_ids(plan: PlanModel, state: StateModel) -> list[str]:
    """Freeze the current triage issue set for validation across stage reruns.

    Q7: a freeze is write-once per run. If a valid freeze already exists
    (the stages are mid-run), it is returned unchanged — re-freezing on
    restart would silently drop issues dispositioned in earlier stages.
    An empty freeze (nothing open at freeze time) is stored as *no key*,
    unifying empty with missing so every reader agrees there is no
    frozen scope to complete against. A corrupt existing freeze raises
    ``TriageScopeCorrupt`` via the coverage reader instead of being
    silently overwritten.
    """
    clear_protected_triage_artifacts(plan, state)
    meta = ensure_triage_meta(plan)
    meta_view = cast(dict[str, Any], meta)
    existing = coverage_open_ids(plan, state)
    if _ACTIVE_TRIAGE_ISSUE_IDS_KEY in meta_view and existing:
        return sorted(existing)
    active_ids = sorted(existing)
    if active_ids:
        meta_view[_ACTIVE_TRIAGE_ISSUE_IDS_KEY] = active_ids
    else:
        meta_view.pop(_ACTIVE_TRIAGE_ISSUE_IDS_KEY, None)
    meta_view.pop(_UNDISPOSITIONED_TRIAGE_ISSUES_KEY, None)
    meta_view.pop(_UNDISPOSITIONED_TRIAGE_COUNT_KEY, None)
    return active_ids


__all__ = [
    "clear_triage_stage_skips",
    "ensure_active_triage_issue_ids",
    "ensure_queue_order",
    "ensure_skipped_map",
    "ensure_triage_meta",
    "has_triage_in_queue",
    "inject_triage_stages",
]
