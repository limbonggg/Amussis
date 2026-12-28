"""Pruning helpers for auto-generated plan clusters."""

from __future__ import annotations

import logging

from amussis.base.enums import Status
from amussis.engine.contracts.plan_types import PlanModel
from amussis.base.coercions import coerce_mapping, coerce_sequence

logger = logging.getLogger(__name__)


def _has_corrupt_issue_ids(cluster: dict) -> bool:
    if "issue_ids_corrupt" in cluster:
        return True
    return "issue_ids" in cluster and not isinstance(cluster.get("issue_ids"), list)


def _warn_corrupt_cluster(name: str, cluster: dict) -> None:
    raw_issue_ids = cluster.get("issue_ids")
    logger.warning(
        "Preserving user-modified cluster %r: issue_ids is "
        "corrupt (%s), cannot verify live membership",
        name,
        cluster.get("issue_ids_corrupt") or type(raw_issue_ids).__name__,
    )


def _prune_user_modified_cluster(
    name: str,
    cluster: dict,
    issues: dict,
    now: str,
) -> int | None:
    """Handle a user-modified candidate; return kept change count or None to delete.

    A user-modified cluster whose members departed is never deleted wholesale —
    user edits to description/action/steps survive; prune membership to the
    alive set and keep the (possibly empty) cluster. A cluster born empty (no
    members ever recorded) has nothing to preserve and falls through to
    deletion (``None``).
    """
    raw_issue_ids = cluster.get("issue_ids")
    if _has_corrupt_issue_ids(cluster):
        _warn_corrupt_cluster(name, cluster)
        return 0
    issue_ids = coerce_sequence(raw_issue_ids)
    if not issue_ids:
        return None
    alive = [
        issue_id
        for issue_id in issue_ids
        if issue_id in issues and issues[issue_id].get("status") == Status.OPEN
    ]
    if len(alive) != len(issue_ids):
        cluster["issue_ids"] = alive
        cluster["updated_at"] = now
        return 1
    return 0


def _delete_cluster(plan: PlanModel, name: str, cluster: dict, clusters: dict, now: str) -> int:
    del clusters[name]
    for issue_id in coerce_sequence(cluster.get("issue_ids")):
        override = coerce_mapping(plan["overrides"]).get(issue_id)
        if override and override.get("cluster") == name:
            override["cluster"] = None
            override["updated_at"] = now
    if plan["active_cluster"] == name:
        plan["active_cluster"] = None
    return 1


def prune_stale_clusters(
    plan: PlanModel,
    issues: dict,
    clusters: dict,
    active_auto_keys: set[str],
    now: str,
) -> int:
    """Delete auto-clusters that no longer have matching groups.

    ``clusters`` must already be normalized: the load repair drops non-object
    values (``ensure_container_types``), and ``auto_cluster_issues`` runs it
    before calling this. A non-object value here is a contract violation, not
    a cluster to skip.
    """
    changes = 0
    for name in list(clusters.keys()):
        cluster = clusters[name]
        if not cluster.get("auto"):
            continue
        cluster_key = cluster.get("cluster_key", "")
        if cluster_key in active_auto_keys:
            continue
        if cluster.get("user_modified"):
            kept_changes = _prune_user_modified_cluster(name, cluster, issues, now)
            if kept_changes is not None:
                changes += kept_changes
                continue
        changes += _delete_cluster(plan, name, cluster, clusters, now)
    return changes


__all__ = ["prune_stale_clusters"]
