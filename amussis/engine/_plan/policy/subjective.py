"""Unified subjective-visibility policy.

A single frozen dataclass computed once per operation replaces the scattered
``has_objective_items`` / ``objective_count`` computations in
``stale_dimensions`` and ``auto_cluster``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from amussis.base.coercions import coerce_mapping
from amussis.base.config import DEFAULT_TARGET_STRICT_SCORE
from amussis.base.enums import Status
from amussis.base.registry import DETECTORS
from amussis.engine.contracts.plan_types import PlanModel
from amussis.engine.contracts.state_reads import scan_path_of as _state_scan_path
from amussis.engine._plan.schema import (
    executable_objective_ids as _executable_objective_ids,
)
from amussis.engine._plan.schema import live_planned_queue_ids
from amussis.engine._state.filtering import issue_in_scan_scope
from amussis.engine.contracts.issues import (
    counts_toward_objective_backlog,
    suppressed_issue_ids,
)
from amussis.engine.contracts.state_reads import work_items_of
from amussis.engine.contracts.state_types import StateModel
from amussis.engine.scan_path_option import (
    _SCAN_PATH_FROM_STATE,
    ScanPathOption,
    _ScanPathFromState,
)
from amussis.engine.confidence_order import CONFIDENCE_ORDER
from amussis.engine.state_api import executable_blocker_ids

NON_OBJECTIVE_DETECTORS: frozenset[str] = frozenset({
    "review", "concerns", "subjective_review", "subjective_assessment",
})


@dataclass(frozen=True)
class SubjectiveVisibility:
    """Immutable snapshot of the subjective-vs-objective balance."""

    has_objective_backlog: bool
    objective_count: int
    unscored_ids: frozenset[str]
    stale_ids: frozenset[str]
    under_target_ids: frozenset[str]

    def should_inject_to_plan(self, fid: str) -> bool:
        """Should this subjective ID be injected into plan queue_order?"""
        if fid in self.unscored_ids:
            return True
        if fid in self.stale_ids:
            return not self.has_objective_backlog
        if fid in self.under_target_ids:
            return not self.has_objective_backlog
        return False

    def should_evict_from_plan(self, fid: str) -> bool:
        """Should this subjective ID be removed from plan queue_order?"""
        if fid in self.unscored_ids:
            return False
        if fid in self.stale_ids or fid in self.under_target_ids:
            return self.has_objective_backlog
        return False

    @property
    def backlog_blocks_rerun(self) -> bool:
        """Preflight: should reruns be blocked?"""
        return self.has_objective_backlog


def _is_evidence_only(issue: Mapping[str, Any]) -> bool:
    """Return True if the issue is below its detector's standalone threshold."""
    detector = issue.get("detector", "")
    meta = DETECTORS.get(detector)
    if meta and meta.standalone_threshold:
        threshold_rank = CONFIDENCE_ORDER.get(meta.standalone_threshold, 9)
        issue_rank = CONFIDENCE_ORDER.get(issue.get("confidence", "low"), 9)
        if issue_rank > threshold_rank:
            return True
    return False


def _counts_as_backlog_issue(
    issue_id: str,
    issue: Mapping[str, Any],
    *,
    forced_ids: set[str],
    resolved_scan_path: str | None,
    skipped_ids: set[str],
) -> bool:
    """Whether one inventory row belongs to the executable objective backlog."""
    if issue.get("status") != Status.OPEN:
        return False
    if not counts_toward_objective_backlog(issue):
        return False
    if issue.get("suppressed"):
        return False
    if issue_id not in forced_ids and _is_evidence_only(issue):
        return False
    if not issue_in_scan_scope(str(issue.get("file", "")), resolved_scan_path):
        return False
    return issue_id not in skipped_ids


def _objective_backlog_count(
    issues: Mapping[str, Any],
    plan: PlanModel | None,
    resolved_scan_path: str | None,
    skipped_ids: set[str],
) -> int:
    """Count executable objective issues visible in the current scope and plan."""
    forced_ids = live_planned_queue_ids(plan)
    objective_issue_ids = [
        issue_id
        for issue_id, issue in issues.items()
        if _counts_as_backlog_issue(
            issue_id,
            issue,
            forced_ids=forced_ids,
            resolved_scan_path=resolved_scan_path,
            skipped_ids=skipped_ids,
        )
    ]

    suppressed_ids = suppressed_issue_ids(issues)
    blocker_ids = executable_blocker_ids(issues)
    return len(
        _executable_objective_ids(
            set(objective_issue_ids),
            plan,
            suppressed_ids=suppressed_ids,
            always_executable_ids=blocker_ids,
        )
    )


def compute_subjective_visibility(
    state: StateModel,
    *,
    target_strict: float = DEFAULT_TARGET_STRICT_SCORE,
    scan_path: ScanPathOption = _SCAN_PATH_FROM_STATE,
    plan: PlanModel | None = None,
) -> SubjectiveVisibility:
    """Build the policy snapshot from current state.

    *scan_path* defaults to ``state["scan_path"]`` so callers don't need to
    thread it manually.  Pass an explicit ``str`` to override, or ``None``
    to disable scope filtering.  When *plan* is set, issues whose IDs
    appear in ``plan["skipped"]`` are excluded.

    Imports policy helpers from ``stale_policy`` so this module remains
    side-effect free and cycle-safe.
    """
    from amussis.engine._plan.policy.stale import (
        current_stale_ids,
        current_under_target_ids,
        current_unscored_ids,
    )

    resolved_scan_path: str | None = (
        _state_scan_path(state)
        if isinstance(scan_path, _ScanPathFromState)
        else scan_path
    )

    issues = (work_items_of(state) or coerce_mapping(state.get("issues")))
    skipped_ids = set(coerce_mapping(plan.get("skipped")).keys()) if plan is not None else set()

    objective_count = _objective_backlog_count(
        issues, plan, resolved_scan_path, skipped_ids,
    )

    unscored = current_unscored_ids(state)
    stale = current_stale_ids(state)
    under_target = current_under_target_ids(state, target_strict=target_strict)

    return SubjectiveVisibility(
        has_objective_backlog=objective_count > 0,
        objective_count=objective_count,
        unscored_ids=frozenset(unscored),
        stale_ids=frozenset(stale),
        under_target_ids=frozenset(under_target),
    )


__all__ = [
    "NON_OBJECTIVE_DETECTORS",
    "SubjectiveVisibility",
    "compute_subjective_visibility",
]
