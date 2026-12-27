"""Helper routines extracted from plan payload normalization."""

from __future__ import annotations

from typing import Any

from amussis.base.output.terminal import safe_display
from amussis.base.repair import RepairReport, discarded_shape


def _record_corrupt_cluster_issue_ids(
    cluster: dict[str, Any],
    cluster_name: object,
    issue_ids: object,
    report: RepairReport | None,
) -> None:
    """Record a replaced non-list ``issue_ids`` value and corruption marker."""
    if "issue_ids" not in cluster:
        return
    if report is not None:
        report_key = f"clusters[{safe_display(cluster_name, limit=0)}].issue_ids"
        report.replaced[report_key] = discarded_shape(issue_ids)
    if cluster.get("user_modified"):
        cluster["issue_ids_corrupt"] = type(issue_ids).__name__


def _repair_cluster_issue_ids(
    cluster: dict[str, Any], cluster_name: object, report: RepairReport | None
) -> None:
    """Repair a cluster's ``issue_ids`` container before membership recovery."""
    issue_ids = cluster.get("issue_ids")
    if isinstance(issue_ids, list):
        if issue_ids:
            cluster.pop("issue_ids_corrupt", None)
        return
    _record_corrupt_cluster_issue_ids(cluster, cluster_name, issue_ids, report)
    cluster["issue_ids"] = []


def _cluster_issue_excluded(
    issue_id: str,
    removed_issue_ids: set[str],
    excluded_issue_ids: set[str] | None,
) -> bool:
    """Return whether a normalized cluster member id is removed or excluded."""
    if issue_id in removed_issue_ids:
        return True
    if excluded_issue_ids is None:
        return False
    return issue_id in excluded_issue_ids
