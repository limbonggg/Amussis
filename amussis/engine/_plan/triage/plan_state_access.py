"""Plan-state accessors for triage workflow helpers."""

from __future__ import annotations

from typing import Any, cast

from amussis.base.exception_sets import PlanGateBlockedError
from amussis.engine.contracts.plan_types import (
    Cluster,
    EpicTriageMeta,
    ExecutionLogEntry,
    PlanModel,
    SkipEntry,
)
from amussis.engine._plan.triage.protection import (
    ProtectedIdsCorrupt,
    protection_refusal_detail,
    require_protected_review_issue_ids,
)

def require_readable_protection(plan: PlanModel) -> set[str]:
    """Return the protected ids, refusing when the persisted record is unreadable.

    Triage stages write dispositions and auto-skips keyed by review issue IDs,
    and they must exclude the protected ones from those writes. The lenient
    accessor returns an empty set for a corrupt record, so the write would touch
    exactly the items protection exists to exclude.
    :func:`require_protected_review_issue_ids` reads the *plan-level* protection
    state, so it also sees the top-level ``epic_triage_meta_corrupt`` marker
    that a meta-only read cannot, and it raises instead of returning an empty
    set. These are user-invoked stage commands, so they refuse rather than
    write an over-approximation.
    """
    try:
        return require_protected_review_issue_ids(plan)
    except ProtectedIdsCorrupt as exc:
        raise PlanGateBlockedError(
            "Cannot record triage automation: "
            f"{protection_refusal_detail(exc.detail)}"
        ) from exc


def ensure_queue_order(plan: PlanModel) -> list[str]:
    """Return queue order, creating the stored list when missing."""
    order = cast(dict[str, Any], plan).get("queue_order")
    if isinstance(order, list):
        return order
    normalized: list[str] = []
    plan["queue_order"] = normalized
    return normalized


def ensure_skipped_map(plan: PlanModel) -> dict[str, SkipEntry]:
    """Return skipped metadata, creating the stored map when missing."""
    skipped = cast(dict[str, Any], plan).get("skipped")
    if isinstance(skipped, dict):
        return cast(dict[str, SkipEntry], skipped)
    normalized: dict[str, SkipEntry] = {}
    plan["skipped"] = normalized
    return normalized


def ensure_cluster_map(plan: PlanModel) -> dict[str, Cluster]:
    """Return cluster map, creating the stored map when missing."""
    clusters = cast(dict[str, Any], plan).get("clusters")
    if isinstance(clusters, dict):
        return cast(dict[str, Cluster], clusters)
    normalized: dict[str, Cluster] = {}
    plan["clusters"] = normalized
    return normalized


def ensure_triage_meta(plan: PlanModel) -> EpicTriageMeta:
    """Return triage metadata, creating the stored map when missing."""
    meta = cast(dict[str, Any], plan).get("epic_triage_meta")
    if isinstance(meta, dict):
        return cast(EpicTriageMeta, meta)
    normalized: EpicTriageMeta = {}
    plan["epic_triage_meta"] = normalized
    return normalized


def ensure_execution_log(plan: PlanModel) -> list[ExecutionLogEntry]:
    """Return execution log, creating the stored list when missing."""
    log = cast(dict[str, Any], plan).get("execution_log")
    if isinstance(log, list):
        normalized = [entry for entry in log if isinstance(entry, dict)]
        if normalized is not log:
            plan["execution_log"] = cast(list[ExecutionLogEntry], normalized)
        return cast(list[ExecutionLogEntry], normalized)
    empty_log: list[ExecutionLogEntry] = []
    plan["execution_log"] = empty_log
    return empty_log


def normalized_issue_id_list(raw_ids: object) -> list[str]:
    """Normalize a raw stored ID collection to strings only."""
    if not isinstance(raw_ids, list):
        return []
    return [issue_id for issue_id in raw_ids if isinstance(issue_id, str)]


__all__ = [
    "ensure_cluster_map",
    "ensure_execution_log",
    "ensure_queue_order",
    "ensure_skipped_map",
    "ensure_triage_meta",
    "normalized_issue_id_list",
    "require_readable_protection",
]
