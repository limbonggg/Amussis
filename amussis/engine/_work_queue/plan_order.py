"""Plan-order and cluster-collapse helpers for work queues."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, TypedDict

from amussis.engine.plan_state import PlanModel
from amussis.base.coercions import coerce_mapping, coerce_sequence, coerce_text
from amussis.base.shell_quoting import quote_shell_arg
from amussis.engine.plan_state import cluster_issue_ids
from amussis.engine._work_queue.plan_order_clusters import (
    _collapse_remaining_items,
    _group_cluster_members,
    _hoisted_manual_clusters,
    _manual_cluster_items,
    _queue_positions,
)
from amussis.engine._work_queue.types import (
    ClusterQueueItem,
    PlanClusterRef,
    WorkQueueItem,
)
from amussis.engine.contracts.plan_annotations import (
    get_issue_description,
    get_issue_note,
    get_issue_override,
)

if TYPE_CHECKING:
    from amussis.state_io import StateModel


def new_item_ids(state: StateModel) -> set[str]:
    """Return issue IDs added in the most recent scan."""
    scan_history = coerce_sequence(state.get("scan_history"))
    if not scan_history:
        return set()
    threshold = coerce_mapping(scan_history[-1]).get("timestamp", "")
    if not threshold:
        return set()
    return {
        issue_id
        for issue_id, issue in (coerce_mapping(state.get("work_items")) or coerce_mapping(state.get("issues"))).items()
        if coerce_text(issue.get("first_seen")) >= threshold
    }


class _DependencyMetadata(TypedDict, total=False):
    """Persisted cluster dependency fields passed through unchanged."""

    depends_on_clusters: list[str]
    dependency_order: int
    priority: int
    execution_status: str


def _deduped_dependencies(value: Any) -> list[str]:
    """Return string dependencies in order with duplicates removed."""
    deduped: list[str] = []
    seen: set[str] = set()
    for dependency in coerce_sequence(value):
        if isinstance(dependency, str) and dependency not in seen:
            seen.add(dependency)
            deduped.append(dependency)
    return deduped


def _optional_int(value: Any) -> int | None:
    """Return *value* when it is an integer, excluding booleans."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _dependency_metadata(cluster_data: dict[str, Any]) -> _DependencyMetadata:
    """Pass through optional persisted cluster dependency fields unchanged."""
    metadata: _DependencyMetadata = {}
    if "depends_on_clusters" in cluster_data:
        metadata["depends_on_clusters"] = _deduped_dependencies(
            cluster_data.get("depends_on_clusters")
        )
    for key in ("dependency_order", "priority"):
        value = _optional_int(cluster_data.get(key))
        if value is not None:
            metadata[key] = value
    execution_status = cluster_data.get("execution_status")
    if isinstance(execution_status, str):
        metadata["execution_status"] = execution_status
    return metadata


def enrich_plan_metadata(items: list[WorkQueueItem], plan: PlanModel) -> None:
    """Stamp plan description, note, and cluster info from overrides."""
    clusters: dict = coerce_mapping(plan.get("clusters"))
    cluster_payloads: dict[Any, PlanClusterRef] = {}

    for item in items:
        issue_id = item["id"]
        description = get_issue_description(plan, issue_id)
        note = get_issue_note(plan, issue_id)
        override = get_issue_override(plan, issue_id)
        if description:
            item["plan_description"] = description
        if note:
            item["plan_note"] = note
        if override.get("cluster"):
            cluster_name = override["cluster"]
            payload = cluster_payloads.get(cluster_name)
            if payload is None:
                cluster_data = coerce_mapping(clusters.get(cluster_name))
                payload = PlanClusterRef(
                    name=cluster_name,
                    description=cluster_data.get("description"),
                    total_items=len(cluster_issue_ids(cluster_data)),
                    action_steps=coerce_sequence(cluster_data.get("action_steps")),
                    **_dependency_metadata(cluster_data),
                )
                cluster_payloads[cluster_name] = payload
            item["plan_cluster"] = PlanClusterRef(**payload)


def stamp_plan_sort_keys(
    items: list[WorkQueueItem],
    plan: PlanModel,
    new_ids: set[str],
) -> None:
    """Stamp ``_plan_position`` and ``_is_new`` on each item.

    These fields are consumed by :func:`item_sort_key` in ``ranking.py``
    to produce the correct final ordering in a single sort pass.
    """
    queue_order: list[str] = coerce_sequence(plan.get("queue_order"))
    skipped_ids: set[str] = set(coerce_mapping(plan.get("skipped")).keys())

    position_map: dict[str, int] = {}
    for idx, issue_id in enumerate(queue_order):
        if issue_id not in skipped_ids:
            position_map[issue_id] = idx

    for item in items:
        item_id = item["id"]
        pos = position_map.get(item_id)
        item["_plan_position"] = pos
        item["_is_new"] = item_id in new_ids


def separate_skipped(
    items: list[WorkQueueItem],
    plan: PlanModel,
) -> tuple[list[WorkQueueItem], list[WorkQueueItem]]:
    """Separate skipped items from the main list.

    Returns ``(non_skipped, skipped)`` so callers can optionally re-append.
    """
    skipped_ids: set[str] = set(coerce_mapping(plan.get("skipped")).keys())
    if not skipped_ids:
        return items, []
    non_skipped: list[WorkQueueItem] = []
    skipped: list[WorkQueueItem] = []
    for item in items:
        if item["id"] in skipped_ids:
            skipped.append(item)
        else:
            non_skipped.append(item)
    return non_skipped, skipped


def cluster_exists(plan: PlanModel, cluster: str | None) -> bool:
    """True when *cluster* names an entry in ``plan["clusters"]``.

    A cluster that exists with no members is a real, empty cluster; a name the
    plan does not carry at all is a typo.  The two must not be conflated: the
    first renders an empty view, the second is refused by the command seam.
    """
    if not cluster:
        return False
    return cluster in coerce_mapping(plan.get("clusters"))


def filter_cluster_focus(
    items: list[WorkQueueItem],
    plan: PlanModel,
    cluster: str | None,
) -> list[WorkQueueItem]:
    """Filter to only cluster members when a cluster focus is active.

    An unknown *cluster* name yields an empty list rather than the whole queue:
    the command seams refuse typos before this is reached, and a name the plan
    does not carry must never be read as "no filter".  A cluster that exists
    but has no members in the current queue is the same empty result — that is
    its correct "no items match" view.

    Plan-level items (``subjective_dimension``, ``workflow_stage``, ...) are
    context kept beside a cluster's members when at least one member is in
    the queue.  They are never substitutes: a cluster with no members in the
    queue (e.g. a planned-only cluster that has not entered execution)
    filters to empty instead of serving those items under its header.
    """
    effective_cluster = cluster or plan.get("active_cluster")
    if not effective_cluster:
        return items
    clusters: dict = coerce_mapping(plan.get("clusters"))
    if effective_cluster not in clusters:
        return []
    cluster_data = coerce_mapping(clusters.get(effective_cluster))
    cluster_member_ids = set(cluster_issue_ids(cluster_data))
    if not cluster_member_ids:
        return []
    _PLAN_ITEM_KINDS = {"subjective_dimension", "workflow_stage", "workflow_action", "triage_stage"}
    if not any(item["id"] in cluster_member_ids for item in items):
        return []
    return [
        item for item in items
        if item["id"] in cluster_member_ids
        or item.get("kind") in _PLAN_ITEM_KINDS
    ]


def _stamp_skip_metadata(item: WorkQueueItem, skipped_map: dict[str, Any]) -> None:
    """Stamp skip details for a skipped item."""
    item["plan_skipped"] = True
    skip_entry = coerce_mapping(skipped_map.get(item["id"]))
    if not skip_entry:
        return
    item["plan_skip_kind"] = skip_entry.get("kind", "temporary")
    skip_reason = skip_entry.get("reason")
    if skip_reason:
        item["plan_skip_reason"] = skip_reason


def stamp_positions(items: list[WorkQueueItem], plan: PlanModel) -> None:
    """Stamp queue_position and plan_skipped metadata on each item."""
    skipped_map: dict = coerce_mapping(plan.get("skipped"))
    skipped_ids: set[str] = set(skipped_map.keys())

    for position, item in enumerate(items):
        item["queue_position"] = position + 1
        if item["id"] in skipped_ids:
            _stamp_skip_metadata(item, skipped_map)


def _cluster_summary(cluster_data: dict[str, Any], member_count: int) -> str:
    """Return the cluster summary adjusted to the current member count."""
    stored_desc = cluster_data.get("description") or ""
    total_in_cluster = len(cluster_issue_ids(cluster_data))
    if stored_desc and total_in_cluster != member_count:
        return stored_desc.replace(str(total_in_cluster), str(member_count))
    return stored_desc or f"{member_count} issues"


def _cluster_command_and_autofix(
    cluster_name: str,
    members: list[WorkQueueItem],
    cluster_data: dict[str, Any],
    detector: str,
) -> tuple[str, str | None]:
    """Return the cluster primary command and its shared autofix hint."""
    from amussis.engine.plan_ops import cluster_autofix_hint

    action = cluster_data.get("action") or ""
    autofix_hint = cluster_autofix_hint(cluster_data, detector=detector)
    cluster_command = (
        f"amussis next --cluster {quote_shell_arg(cluster_name)} --count 10"
    )
    if autofix_hint:
        if not all(
            member.get("primary_command") == autofix_hint for member in members
        ):
            autofix_hint = None
        return cluster_command, autofix_hint
    return action or cluster_command, autofix_hint


def _build_cluster_meta(
    cluster_name: str, members: list[WorkQueueItem], cluster_data: dict[str, Any]
) -> WorkQueueItem:
    """Build a cluster meta-item from its member items."""
    detector = members[0].get("detector", "") if members else ""
    from amussis.engine.plan_ops import (
        infer_cluster_action_type,
        infer_cluster_execution_policy,
    )

    action_type = infer_cluster_action_type(cluster_data, detector=detector)
    summary = _cluster_summary(cluster_data, len(members))
    primary_command, autofix_hint = _cluster_command_and_autofix(
        cluster_name, members, cluster_data, detector
    )
    estimated_impact = max(
        (m.get("estimated_impact", 0.0) for m in members), default=0.0
    )
    dependency_metadata = _dependency_metadata(cluster_data)
    dependency_metadata.setdefault("execution_status", "review")

    cluster_item: ClusterQueueItem = {
        "id": cluster_name,
        "kind": "cluster",
        "action_type": action_type,
        "summary": summary,
        "members": members,
        "member_count": len(members),
        "primary_command": primary_command,
        "autofix_hint": autofix_hint,
        "cluster_name": cluster_name,
        "cluster_auto": bool(cluster_data.get("auto")),
        "cluster_optional": bool(cluster_data.get("optional")),
        "execution_policy": infer_cluster_execution_policy(
            cluster_data,
            detector=detector,
        ),
        **dependency_metadata,
        "confidence": "high",
        "detector": detector,
        "file": "",
        "estimated_impact": estimated_impact,
        "action_steps": coerce_sequence(cluster_data.get("action_steps")),
    }
    return cluster_item


def _cluster_membership(clusters: dict[str, dict[str, Any]]) -> dict[str, str]:
    """Map issue IDs to their owning cluster, preferring manual clusters."""
    fid_to_cluster: dict[str, str] = {}
    for name, cluster in clusters.items():
        for issue_id in cluster_issue_ids(cluster):
            if issue_id not in fid_to_cluster or not cluster.get("auto"):
                fid_to_cluster[issue_id] = name
    return fid_to_cluster


def _build_cluster_meta_items(
    cluster_members: dict[str, list[WorkQueueItem]],
    clusters: dict[str, dict[str, Any]],
) -> dict[str, WorkQueueItem]:
    """Build meta-items for clusters with at least two queued members."""
    meta_items: dict[str, WorkQueueItem] = {}
    for cname, members in cluster_members.items():
        if len(members) < 2:
            continue
        meta_items[cname] = _build_cluster_meta(
            cname, members, clusters.get(cname, {})
        )
    return meta_items


def collapse_clusters(items: list[WorkQueueItem], plan: PlanModel) -> list[WorkQueueItem]:
    """Replace cluster member items with single cluster meta-items.

    Both auto-clusters and manual (triage) clusters are collapsed.  Manual
    clusters are inserted at the front in explicit priority order so
    work appears before auto-clustered mechanical items.
    """
    clusters = {
        name: coerce_mapping(value)
        for name, value in coerce_mapping(plan.get("clusters")).items()
    }
    if not clusters:
        return items

    fid_to_cluster = _cluster_membership(clusters)
    if not fid_to_cluster:
        return items

    cluster_members = _group_cluster_members(items, fid_to_cluster)
    meta_items = _build_cluster_meta_items(cluster_members, clusters)
    queue_order, queue_positions = _queue_positions(plan)
    hoisted_names = _hoisted_manual_clusters(
        clusters, cluster_members, queue_positions, len(queue_order)
    )
    hoisted = set(hoisted_names)
    rest = _collapse_remaining_items(items, fid_to_cluster, hoisted, meta_items)
    manual_result = _manual_cluster_items(hoisted_names, meta_items, cluster_members)
    collapsed = manual_result + rest
    stamp_positions(collapsed, plan)
    return collapsed


__all__ = [
    "cluster_exists",
    "collapse_clusters",
    "enrich_plan_metadata",
    "filter_cluster_focus",
    "new_item_ids",
    "separate_skipped",
    "stamp_plan_sort_keys",
    "stamp_positions",
]
