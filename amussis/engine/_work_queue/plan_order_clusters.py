"""Cluster grouping and collapse helpers for plan-order work queues."""

from typing import Any

from amussis.base.coercions import coerce_sequence
from amussis.engine.plan_state import PlanModel
from amussis.engine._work_queue.types import WorkQueueItem


def _group_cluster_members(
    items: list[WorkQueueItem], fid_to_cluster: dict[str, str]
) -> dict[str, list[WorkQueueItem]]:
    """Group queue items by their owning cluster."""
    cluster_members: dict[str, list[WorkQueueItem]] = {}
    for item in items:
        cname = fid_to_cluster.get(item.get("id", ""))
        if cname:
            cluster_members.setdefault(cname, []).append(item)
    return cluster_members


def _queue_positions(plan: PlanModel) -> tuple[list[str], dict[str, int]]:
    """Return the persisted queue order and first-seen positions."""
    queue_order: list[str] = coerce_sequence(plan.get("queue_order"))
    queue_positions: dict[str, int] = {}
    for position, issue_id in enumerate(queue_order):
        queue_positions.setdefault(issue_id, position)
    return queue_order, queue_positions


def _manual_cluster_is_hoisted(
    name: str,
    clusters: dict[str, dict[str, Any]],
    cluster_members: dict[str, list[WorkQueueItem]],
    queue_positions: dict[str, int],
) -> bool:
    """Return whether a manual cluster must be hoisted ahead of the queue."""
    if isinstance(clusters[name].get("priority"), int):
        return True
    return any(
        member["id"] in queue_positions for member in cluster_members[name]
    )


def _manual_cluster_sort_key(
    name: str,
    clusters: dict[str, dict[str, Any]],
    cluster_members: dict[str, list[WorkQueueItem]],
    queue_positions: dict[str, int],
    queue_length: int,
    insertion_positions: dict[str, int],
) -> tuple[int, int, int]:
    """Sort hoisted manual clusters by priority, queue position, insertion."""
    priority = clusters[name].get("priority")
    normalized_priority = priority if isinstance(priority, int) else 1_000_000
    first_queue_position = min(
        (
            queue_positions[member["id"]]
            for member in cluster_members[name]
            if member["id"] in queue_positions
        ),
        default=queue_length,
    )
    return (
        normalized_priority,
        first_queue_position,
        insertion_positions[name],
    )


def _hoisted_manual_clusters(
    clusters: dict[str, dict[str, Any]],
    cluster_members: dict[str, list[WorkQueueItem]],
    queue_positions: dict[str, int],
    queue_length: int,
) -> list[str]:
    """Return manual cluster names hoisted to the front in display order."""
    insertion_positions = {
        name: index for index, name in enumerate(clusters)
    }
    manual_candidates = [
        name
        for name, cluster in clusters.items()
        if not cluster.get("auto") and name in cluster_members
    ]
    return sorted(
        (
            name
            for name in manual_candidates
            if _manual_cluster_is_hoisted(
                name, clusters, cluster_members, queue_positions
            )
        ),
        key=lambda name: _manual_cluster_sort_key(
            name,
            clusters,
            cluster_members,
            queue_positions,
            queue_length,
            insertion_positions,
        ),
    )


def _collapse_remaining_items(
    items: list[WorkQueueItem],
    fid_to_cluster: dict[str, str],
    hoisted: set[str],
    meta_items: dict[str, WorkQueueItem],
) -> list[WorkQueueItem]:
    """Collapse non-hoisted clusters in place, keeping item order."""
    seen_clusters: set[str] = set()
    rest: list[WorkQueueItem] = []
    for item in items:
        cname = fid_to_cluster.get(item.get("id", ""))
        if cname and cname in hoisted:
            continue
        if cname and cname in meta_items:
            if cname not in seen_clusters:
                seen_clusters.add(cname)
                rest.append(meta_items[cname])
        else:
            rest.append(item)
    return rest


def _manual_cluster_items(
    hoisted_names: list[str],
    meta_items: dict[str, WorkQueueItem],
    cluster_members: dict[str, list[WorkQueueItem]],
) -> list[WorkQueueItem]:
    """Return hoisted cluster meta-items or raw members when uncollapsed."""
    manual_result: list[WorkQueueItem] = []
    for name in hoisted_names:
        if name in meta_items:
            manual_result.append(meta_items[name])
        else:
            manual_result.extend(cluster_members[name])
    return manual_result
