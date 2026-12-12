"""Describe the item the execution queue serves first.

The queue's serving order is the lifecycle contract: on a fresh boundary the
initial subjective review runs before objective execution.  Display surfaces
that tell an agent to run ``amussis next`` must describe that item, not an
impact-ranked narrative action whose order is unrelated to the queue.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from amussis.engine._state.issue_semantics import is_assessment_request
from amussis.engine.work_queue import build_execution_queue
from amussis.engine.work_queue import (
    QueueBuildOptions,
    cluster_exists,
    collapse_clusters,
    filter_cluster_focus,
)

if TYPE_CHECKING:
    from amussis.engine.plan_state import PlanModel
    from amussis.engine.work_queue import WorkQueueItem
    from amussis.state_io import StateModel


def served_queue_head(
    state: StateModel,
    plan: PlanModel | None,
) -> WorkQueueItem | None:
    """Return the item ``next`` renders first, or ``None`` for an empty queue.

    Mirrors the view transforms in ``next``: a persisted cluster focus filters
    the queue, no focus collapses plan clusters into one meta item, and a stale
    focus renders the uncollapsed queue (``next`` drops the name but does not
    fall back to the cluster view).  Asking the same builder ``next`` uses is
    what keeps these surfaces from inventing an order of their own.
    """
    if not isinstance(plan, dict) or not plan:
        return None
    result = build_execution_queue(
        state,
        options=QueueBuildOptions(
            status="open",
            count=None,
            plan=cast(dict[str, Any], plan),
            include_skipped=False,
        ),
    )
    items = list(result.get("items") or [])
    if not items:
        return None
    active_cluster = plan.get("active_cluster")
    if isinstance(active_cluster, str) and active_cluster:
        if cluster_exists(plan, active_cluster):
            items = filter_cluster_focus(items, plan, active_cluster)
    else:
        items = collapse_clusters(items, plan)
    return items[0] if items else None


def subjective_review_head(
    state: StateModel,
    plan: PlanModel | None,
) -> WorkQueueItem | None:
    """Return the served head only when it is subjective review work."""
    head = served_queue_head(state, plan)
    if head is None:
        return None
    if head.get("kind") == "subjective_dimension":
        return head
    if (
        head.get("kind") == "cluster"
        and head.get("detector") == "subjective_assessment"
    ):
        return head
    if is_assessment_request(head):
        return head
    return None


__all__ = ["served_queue_head", "subjective_review_head"]
