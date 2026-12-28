"""Lifecycle and reset mutations for plan operations."""

from __future__ import annotations

from typing import Any, cast

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.engine._plan.operations.meta import append_log_entry
from amussis.engine._plan.operations.promoted_ids import prune_promoted_ids
from amussis.engine.contracts.plan_types import (
    PlanModel,
    SkipEntry,
)
from amussis.engine._plan.schema import (
    empty_plan,
    ensure_plan_defaults,
)
from amussis.engine.contracts.issues import utc_now


def set_focus(plan: PlanModel, cluster_name: str) -> None:
    """Set the active cluster focus.

    The done check goes through the canonical semantic reader:
    ``"Done"``/``" DONE "`` are done, and a raw-string compare would
    happily focus a completed cluster. Review/deferred clusters may
    still be focused explicitly — serving backlog is the user's call
    here; the hijack guard lives in ``clear_focus_if_cluster_empty``.
    """
    ensure_plan_defaults(plan)
    if cluster_name not in plan["clusters"]:
        raise ValueError(f"Cluster {cluster_name!r} does not exist")
    cluster = plan["clusters"][cluster_name]
    from amussis.engine._plan.operations.cluster.semantics import (
        EXECUTION_STATUS_DONE,
        infer_cluster_execution_status,
    )

    if infer_cluster_execution_status(cast(dict[str, Any], cluster)) == EXECUTION_STATUS_DONE:
        raise ValueError(f"Cluster {cluster_name!r} is already completed")
    plan["active_cluster"] = cluster_name


def clear_focus(plan: PlanModel) -> None:
    """Clear the active cluster focus."""
    ensure_plan_defaults(plan)
    plan["active_cluster"] = None


def clear_focus_if_cluster_empty(plan: PlanModel) -> None:
    """Clear focus when a normalized active cluster has no queue members."""
    active = plan["active_cluster"]
    if not active:
        return
    cluster = coerce_mapping(coerce_mapping(plan["clusters"]).get(active))
    issue_ids = coerce_sequence(cluster.get("issue_ids"))
    if not issue_ids:
        plan["active_cluster"] = None
        return
    queue_order = set(coerce_sequence(plan["queue_order"]))
    skipped_ids = set(coerce_mapping(plan["skipped"]))
    # A focused cluster whose remaining members are all skipped has
    # no servable work — clear focus instead of serving parked work.
    # (Skipped members are never in queue_order, so the queue check
    # alone already covers this; the explicit skip check keeps the
    # intent readable and guards queue corruption.)
    if not any(
        issue_id in queue_order and issue_id not in skipped_ids
        for issue_id in issue_ids
    ):
        plan["active_cluster"] = None


def reset_plan(plan: PlanModel) -> None:
    """Reset plan to empty state, preserving version and created timestamp.

    Sets ``plan_start_scores`` to a sentinel so the next scan seeds real
    scores instead of incorrectly treating the reset as a completed cycle.

    The forward-incompatible marker is a verdict about the document on disk,
    not about its contents: clearing the keys must not drop it, or a reset
    would rewrite a newer-version file as the current schema.
    """
    view = cast(dict[str, Any], plan)
    created = plan["created"]
    forward_incompatible = plan.get("_forward_incompatible")
    view.clear()
    for k, v in empty_plan().items():
        view[k] = v
    view["created"] = created
    view["plan_start_scores"] = {"reset": True}
    if forward_incompatible:
        view["_forward_incompatible"] = forward_incompatible


def _remove_from_clusters(
    plan: PlanModel, fid: str, removed_by_cluster: dict[str, list[str]]
) -> bool:
    removed = False
    for cluster_name, cluster in coerce_mapping(plan["clusters"]).items():
        ids = coerce_sequence(coerce_mapping(cluster).get("issue_ids"))
        if fid not in ids:
            continue
        ids.remove(fid)
        removed_by_cluster.setdefault(cluster_name, []).append(fid)
        removed = True
    return removed


def _clear_override_cluster(plan: PlanModel, fid: str) -> None:
    override = coerce_mapping(plan["overrides"]).get(fid)
    if override and override.get("cluster"):
        override["cluster"] = None
        override["updated_at"] = utc_now()


def purge_ids(plan: PlanModel, issue_ids: list[str]) -> int:
    """Remove issue IDs from the plan entirely.

    Cleans queue_order, skipped, and all cluster memberships.
    Does NOT touch overrides (descriptions/notes are kept for history).
    Returns count of IDs that were actually present somewhere.
    """
    ensure_plan_defaults(plan)
    purge_set = set(issue_ids)
    prune_promoted_ids(plan, purge_set)

    order: list[str] = plan["queue_order"]
    skipped: dict[str, SkipEntry] = plan["skipped"]
    removed_by_cluster: dict[str, list[str]] = {}
    found = 0
    for fid in issue_ids:
        was_present = False
        if fid in order:
            order.remove(fid)
            was_present = True
        if fid in skipped:
            skipped.pop(fid)
            was_present = True
        if _remove_from_clusters(plan, fid, removed_by_cluster):
            was_present = True
        _clear_override_cluster(plan, fid)
        if was_present:
            found += 1

    for cluster_name, removed_ids in removed_by_cluster.items():
        append_log_entry(
            plan,
            "cluster_remove",
            issue_ids=removed_ids,
            cluster_name=cluster_name,
            actor="system",
        )
    clear_focus_if_cluster_empty(plan)
    return found


__all__ = [
    "clear_focus",
    "clear_focus_if_cluster_empty",
    "purge_ids",
    "reset_plan",
    "set_focus",
]
