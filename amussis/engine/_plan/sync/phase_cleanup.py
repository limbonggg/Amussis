"""Cleanup helpers for stale synthetic queue items across lifecycle phases."""

from __future__ import annotations

from collections.abc import Iterable

from amussis.base.coercions import coerce_sequence
from amussis.engine._plan.schema.constants import (
    TRIAGE_PREFIX,
    WORKFLOW_PREFIX,
)
from amussis.engine.contracts.plan_types import PlanModel
from amussis.engine._plan.schema import ensure_plan_defaults


def _phase_prefixes(phase: str) -> tuple[str, ...]:
    """Map a display phase to the synthetic prefixes that should be pruned."""
    if phase == "workflow":
        return ()
    if phase in {"triage", "review"}:
        return (WORKFLOW_PREFIX,)
    if phase == "execute":
        return (WORKFLOW_PREFIX, TRIAGE_PREFIX)
    return ()


def _matches_any_prefix(issue_id: str, prefixes: Iterable[str]) -> bool:
    return any(issue_id.startswith(prefix) for prefix in prefixes)


def _is_prunable(issue_id: object, prefixes: Iterable[str]) -> bool:
    return isinstance(issue_id, str) and _matches_any_prefix(issue_id, prefixes)


def _prune_queue_order(plan: PlanModel, prefixes: Iterable[str]) -> list[str]:
    pruned: list[str] = []
    seen: set[str] = set()
    kept_order: list[str] = []
    for raw_id in coerce_sequence(plan["queue_order"]):
        if not _is_prunable(raw_id, prefixes):
            kept_order.append(raw_id)
            continue
        if raw_id not in seen:
            pruned.append(raw_id)
            seen.add(raw_id)
    plan["queue_order"] = kept_order
    return pruned


def _prune_promoted_ids(plan: PlanModel, prefixes: Iterable[str]) -> None:
    promoted: object = plan.get("promoted_ids")
    if isinstance(promoted, list):
        plan["promoted_ids"] = [
            issue_id
            for issue_id in promoted
            if not _is_prunable(issue_id, prefixes)
        ]


def _prune_overrides(plan: PlanModel, prefixes: Iterable[str]) -> None:
    overrides: object = plan["overrides"]
    if isinstance(overrides, dict):
        for issue_id in list(overrides):
            if _is_prunable(issue_id, prefixes):
                overrides.pop(issue_id, None)


def _prune_cluster_members(plan: PlanModel, prefixes: Iterable[str]) -> None:
    clusters: object = plan["clusters"]
    if not isinstance(clusters, dict):
        return
    for cluster in clusters.values():
        if not isinstance(cluster, dict):
            continue
        issue_ids = cluster.get("issue_ids")
        if not isinstance(issue_ids, list):
            continue
        cluster["issue_ids"] = [
            issue_id for issue_id in issue_ids if not _is_prunable(issue_id, prefixes)
        ]


def _clear_emptied_active_cluster(plan: PlanModel) -> None:
    active = plan.get("active_cluster")
    if active is None:
        return
    clusters: object = plan["clusters"]
    active_cluster = clusters.get(active) if isinstance(clusters, dict) else None
    if isinstance(active_cluster, dict) and not active_cluster.get("issue_ids"):
        plan["active_cluster"] = None


def prune_synthetic_for_phase(plan: PlanModel, phase: str) -> list[str]:
    """Remove synthetic IDs that should not survive into ``phase``."""
    ensure_plan_defaults(plan)
    prefixes = _phase_prefixes(phase)
    if not prefixes:
        return []

    pruned = _prune_queue_order(plan, prefixes)
    # Promoted ids and focus must not outlive the pruned work: a
    # stale promoted id keeps matching future queue candidates, and a
    # focus pointing at an emptied cluster hijacks the next command.
    _prune_promoted_ids(plan, prefixes)
    _prune_overrides(plan, prefixes)
    _prune_cluster_members(plan, prefixes)
    _clear_emptied_active_cluster(plan)
    return pruned


__all__ = ["prune_synthetic_for_phase"]
