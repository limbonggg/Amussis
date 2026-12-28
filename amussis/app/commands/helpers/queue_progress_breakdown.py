"""Private computation helpers for plan-aware queue breakdowns."""

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.enums import Status
from amussis.engine.work_queue import is_subjective_queue_item

_WORKFLOW_KINDS = ("workflow_stage", "workflow_action")
_NON_QUEUED_BACKLOG_GATED_PHASES = frozenset(
    {
        "scan",
        "review_initial",
        "review",
        "assessment",
        "workflow",
        "triage",
    }
)


def _collect_snapshot_item_ids(
    items: Iterable[object], item_ids: set[str]
) -> None:
    for item in items:
        if not isinstance(item, dict):
            continue
        item_id = item.get("id")
        if isinstance(item_id, str) and item_id:
            item_ids.add(item_id)


def snapshot_item_ids(snapshot: object) -> set[str] | None:
    """Return all live queue item IDs represented by a snapshot.

    When tests stub ``snapshot`` with only a ``phase`` attribute, return
    ``None``: with no partition evidence, nothing can be called stale.
    """
    partition_names = (
        "execution_items",
        "backlog_items",
        "all_objective_items",
        "all_initial_review_items",
        "all_postflight_assessment_items",
        "all_postflight_review_items",
        "all_scan_items",
        "all_postflight_workflow_items",
        "all_postflight_triage_items",
    )
    item_ids: set[str] = set()
    saw_partition = False
    for name in partition_names:
        items = getattr(snapshot, name, None)
        if items is None:
            continue
        saw_partition = True
        _collect_snapshot_item_ids(items, item_ids)
    if not saw_partition:
        return None
    return item_ids


def count_queue_categories(
    items: Sequence[Mapping[str, Any]],
) -> tuple[int, int]:
    """Return ``(subjective, workflow)`` counts for collapsed queue *items*."""
    subjective = sum(1 for item in items if is_subjective_queue_item(item))
    workflow = sum(1 for item in items if item.get("kind") in _WORKFLOW_KINDS)
    return subjective, workflow


def count_stale_plan_ordered(
    plan: Mapping[str, Any] | None, snapshot: object
) -> int:
    """Count plan-ordered ids the snapshot does not represent as live."""
    if not plan:
        return 0
    queue_order = coerce_sequence(plan.get("queue_order"))
    skipped_ids = set(coerce_mapping(plan.get("skipped")).keys())
    current_item_ids = snapshot_item_ids(snapshot)
    if current_item_ids is None:
        return 0
    return sum(
        1
        for fid in queue_order
        if fid not in skipped_ids and fid not in current_item_ids
    )


def count_canonical_objective(items: Sequence[Mapping[str, Any]]) -> int:
    """Count non-subjective, non-workflow entries in the canonical queue."""
    return sum(
        1
        for item in items
        if not is_subjective_queue_item(item)
        and item.get("kind") not in _WORKFLOW_KINDS
    )


def non_queued_objective_backlog(
    objective_backlog: int,
    canonical_items: Sequence[Mapping[str, Any]],
    lifecycle_phase: str | None,
) -> int:
    """Objective backlog not represented by the canonical queue."""
    canonical_objective = count_canonical_objective(canonical_items)
    if lifecycle_phase in _NON_QUEUED_BACKLOG_GATED_PHASES:
        return 0
    return max(0, objective_backlog - canonical_objective)


def focus_cluster_summary(
    plan: Mapping[str, Any] | None,
    *,
    focus: str | None,
    focus_resolved: bool,
    all_issues: Mapping[str, Any],
) -> tuple[str | None, int, int]:
    """Return ``(focus_cluster, open_member_count, member_total)``."""
    if not plan:
        return None, 0, 0
    active = focus if focus_resolved else (focus or plan.get("active_cluster"))
    if not active:
        return None, 0, 0
    cluster_data = coerce_mapping(coerce_mapping(plan.get("clusters")).get(active))
    cluster_member_ids = set(coerce_sequence(cluster_data.get("issue_ids")))
    if not cluster_member_ids:
        return None, 0, 0
    open_issues = {
        fid
        for fid, issue in all_issues.items()
        if issue.get("status") == Status.OPEN
    }
    return active, len(cluster_member_ids & open_issues), len(cluster_member_ids)
