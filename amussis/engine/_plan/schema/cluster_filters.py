"""Shared cluster-membership filtering for plan schema and sync passes."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any


def filter_cluster_issue_ids(
    plan: Mapping[str, Any],
    keep: Callable[[object], bool],
) -> None:
    """Filter every cluster's ``issue_ids`` through *keep* in place.

    Malformed shapes (a non-mapping ``clusters`` or cluster entry, a non-list
    ``issue_ids``) are left untouched, the same tolerant rule the load repair
    and phase cleanup passes use everywhere else.
    """
    clusters = plan.get("clusters")
    if not isinstance(clusters, dict):
        return
    for cluster in clusters.values():
        if not isinstance(cluster, dict):
            continue
        issue_ids = cluster.get("issue_ids")
        if isinstance(issue_ids, list):
            cluster["issue_ids"] = [
                issue_id for issue_id in issue_ids if keep(issue_id)
            ]


__all__ = ["filter_cluster_issue_ids"]
