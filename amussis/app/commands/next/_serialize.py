"""Private serialization helpers for the `next` command output."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from amussis.app.commands.next.render_support import behavioral_hotspot_multiplier
from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.engine.work_queue import (
    ItemTemporal,
    SerializedClusterMember,
    SerializedQueueItem,
    WorkQueueItem,
    item_temporal,
)

_CLUSTER_MEMBER_SAMPLE_LIMIT = 25


def _deduplicated(values: Sequence[Any]) -> list[str]:
    """Order-preserving dedup of string declared dependencies."""
    deduped: list[str] = []
    seen: set[str] = set()
    for value in values:
        if isinstance(value, str) and value not in seen:
            seen.add(value)
            deduped.append(value)
    return deduped


def _valid_dependency_metadata(source: Mapping[str, Any]) -> dict[str, Any]:
    """Only typed int/int/str dependency metadata crosses into output."""
    metadata: dict[str, Any] = {}
    for key in ("dependency_order", "priority"):
        value = source.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            metadata[key] = value
    execution_status = source.get("execution_status")
    if isinstance(execution_status, str):
        metadata["execution_status"] = execution_status
    return metadata


def _temporal_of(
    item: WorkQueueItem,
    *,
    item_temporal_fn: Callable[[Mapping[str, Any]], dict[str, Any]] = item_temporal,
) -> ItemTemporal | None:
    """Temporal provenance for work-item kinds; ``None`` for synthetic items.

    Synthetic queue items (workflow stages, subjective dimensions,
    clusters) carry no persisted work-item history, so stamping them
    with a fabricated "never resolved" would claim a history they do
    not have. Only concrete issue items — and cluster members, which are
    issues — get the block.
    """
    if item.get("kind") not in (None, "issue"):
        return None
    return ItemTemporal(**item_temporal_fn(item))


def _serialize_cluster_member(
    member: WorkQueueItem,
    *,
    hotspot_fn: Callable[[Mapping[str, Any]], float | None] = (
        behavioral_hotspot_multiplier
    ),
    item_temporal_fn: Callable[[Mapping[str, Any]], dict[str, Any]] = item_temporal,
) -> SerializedClusterMember:
    """Serialize a cluster member without nested plan metadata."""
    serialized: SerializedClusterMember = {
        "id": member.get("id"),
        "confidence": member.get("confidence"),
        "detector": member.get("detector"),
        "file": member.get("file"),
        "summary": member.get("summary"),
        "status": member.get("status"),
    }
    serialized["kind"] = member.get("kind", "issue")
    serialized["primary_command"] = member.get("primary_command")
    member_temporal = _temporal_of(member, item_temporal_fn=item_temporal_fn)
    if member_temporal is not None:
        serialized["temporal"] = member_temporal
    hotspot = hotspot_fn(member)
    if hotspot is not None:
        serialized["behavioral_hotspot"] = hotspot
    return serialized


def _serialize_cluster_item(
    item: WorkQueueItem,
    *,
    hotspot_fn: Callable[[Mapping[str, Any]], float | None] = (
        behavioral_hotspot_multiplier
    ),
    item_temporal_fn: Callable[[Mapping[str, Any]], dict[str, Any]] = item_temporal,
) -> SerializedQueueItem:
    """Serialize cluster queue meta-items with sampled members."""
    members_raw = item.get("members", [])
    serialized_members = [
        _serialize_cluster_member(
            member,
            hotspot_fn=hotspot_fn,
            item_temporal_fn=item_temporal_fn,
        )
        for member in members_raw[:_CLUSTER_MEMBER_SAMPLE_LIMIT]
    ]
    member_count = int(item.get("member_count", len(members_raw)))
    serialized_cluster: SerializedQueueItem = {
        "id": item.get("id"),
        "action_type": item.get("action_type", "manual_fix"),
        "summary": item.get("summary"),
        "member_count": member_count,
        "members": serialized_members,
        "cluster_name": item.get("cluster_name", item.get("id")),
        "cluster_auto": item.get("cluster_auto", True),
        "detector": item.get("detector"),
        "depends_on_clusters": _deduplicated(
            coerce_sequence(item.get("depends_on_clusters"))
        ),
    }
    serialized_cluster["kind"] = "cluster"
    serialized_cluster["primary_command"] = item.get("primary_command")
    queue_position = item.get("queue_position")
    if queue_position:
        serialized_cluster["queue_position"] = queue_position
    if member_count > len(serialized_members):
        serialized_cluster["members_truncated"] = True
        serialized_cluster["members_sample_limit"] = _CLUSTER_MEMBER_SAMPLE_LIMIT

    autofix_hint = item.get("autofix_hint")
    if autofix_hint:
        serialized_cluster["autofix_hint"] = autofix_hint
    action_steps = coerce_sequence(item.get("action_steps"))
    if action_steps:
        serialized_cluster["action_steps"] = action_steps
    for key, value in _valid_dependency_metadata(item).items():
        serialized_cluster[key] = value
    dependency_warnings = coerce_sequence(item.get("dependency_warnings"))
    if dependency_warnings:
        serialized_cluster["dependency_warnings"] = list(dependency_warnings)
    return serialized_cluster


def _serialize_issue_item_base(
    item: WorkQueueItem,
    *,
    hotspot_fn: Callable[[Mapping[str, Any]], float | None] = (
        behavioral_hotspot_multiplier
    ),
    item_temporal_fn: Callable[[Mapping[str, Any]], dict[str, Any]] = item_temporal,
) -> SerializedQueueItem:
    """Serialize core issue fields shared across output modes."""
    serialized: SerializedQueueItem = {
        "id": item.get("id"),
        "confidence": item.get("confidence"),
        "detector": item.get("detector"),
        "file": item.get("file"),
        "summary": item.get("summary"),
        "detail": coerce_mapping(item.get("detail")),
        "status": item.get("status"),
    }
    serialized["kind"] = item.get("kind", "issue")
    serialized["primary_command"] = item.get("primary_command")
    temporal = _temporal_of(item, item_temporal_fn=item_temporal_fn)
    if temporal is not None:
        serialized["temporal"] = temporal
    hotspot = hotspot_fn(item)
    if hotspot is not None:
        serialized["behavioral_hotspot"] = hotspot
    return serialized
