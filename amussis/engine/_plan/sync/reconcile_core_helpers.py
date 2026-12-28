"""Decomposition helpers for supersession reconciliation.

``reconcile_core`` keeps the public entrypoints; this module holds the
per-cluster and per-reference helpers they delegate to.
"""

from __future__ import annotations

from typing import Any

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.enums import Status
from amussis.engine._plan.operations.meta import append_log_entry
from amussis.engine._plan.operations.promoted_ids import prune_promoted_ids
from amussis.engine._plan.policy.stale import (
    id_kept_from_other_language,
    issue_exists_in_state,
)
from amussis.engine._plan.schema.skip_policy import skip_kind_state_status
from amussis.engine.contracts.plan_types import PlanModel
from amussis.engine.contracts.state_reads import work_items_of
from amussis.engine.contracts.state_types import StateModel

_ALIVE_STATUSES = frozenset({Status.OPEN, Status.DEFERRED, Status.TRIAGED_OUT})


def _has_durable_skip(plan: PlanModel, issue_id: str) -> bool:
    entry = coerce_mapping(plan["skipped"]).get(issue_id, {})
    return skip_kind_state_status(str(entry.get("kind", ""))) in {
        Status.FALSE_POSITIVE, Status.WONTFIX,
    }


def _kept_by_sibling(
    state: StateModel,
    fid: str,
    known_ids: set[str] | None,
    has_unreadable_sibling: bool,
) -> bool:
    return id_kept_from_other_language(
        state,
        fid,
        known_ids=known_ids,
        has_unreadable_sibling=has_unreadable_sibling,
    )


def remove_issue_from_cluster(
    plan: PlanModel,
    name: str,
    cluster: dict[str, Any],
    issue_id: str,
    *,
    reason: str,
) -> None:
    ids = coerce_sequence(cluster.get("issue_ids"))
    if issue_id in ids:
        ids.remove(issue_id)
        append_log_entry(
            plan,
            "cluster_remove",
            issue_ids=[issue_id],
            cluster_name=name,
            actor="system",
            detail={"reason": reason},
        )
    for step in coerce_sequence(cluster.get("action_steps")):
        if isinstance(step, dict):
            refs = coerce_sequence(step.get("issue_refs"))
            step["issue_refs"] = [fid for fid in refs if fid != issue_id]


def clear_override_cluster(plan: PlanModel, issue_id: str, now: str) -> None:
    override = coerce_mapping(plan["overrides"]).get(issue_id)
    if override and override.get("cluster"):
        override["cluster"] = None
        override["updated_at"] = now


def manual_cluster_holding(
    clusters: dict[str, Any], issue_id: str
) -> str | None:
    for name, cluster in clusters.items():
        if cluster.get("auto"):
            continue
        if issue_id in coerce_sequence(cluster.get("issue_ids")):
            return name
    return None


def override_origin_cluster(
    clusters: dict[str, Any], override: object
) -> str | None:
    if not isinstance(override, dict):
        return None
    origin = override.get("cluster")
    if not isinstance(origin, str) or not origin:
        return None
    cluster = clusters.get(origin)
    if cluster is None or cluster.get("auto"):
        return None
    return origin


def nonactionable_reference_action(
    plan: PlanModel, fid: str, issue: dict[str, Any]
) -> tuple[str, str]:
    """Classify an existing non-alive or suppressed action reference."""
    suppressed = bool(issue.get("suppressed"))
    alive = issue.get("status") in _ALIVE_STATUSES
    if alive and not suppressed:
        return "keep", ""
    if suppressed and alive:
        return "remove", "suppressed finding"
    if _has_durable_skip(plan, fid):
        return "remove", "durable skip"
    return "supersede", ""


def _issue_alive_in_map(issues_map: dict[str, Any], fid: str) -> bool:
    issue = issues_map.get(fid)
    return isinstance(issue, dict) and issue.get("status") in _ALIVE_STATUSES


def drop_revived_durable_tombstones(
    plan: PlanModel,
    state: StateModel,
    *,
    known_ids: set[str] | None,
    has_unreadable_sibling: bool,
) -> int:
    superseded = coerce_mapping(plan["superseded"])
    changes = 0
    for fid in list(superseded):
        if not _has_durable_skip(plan, fid):
            continue
        if issue_exists_in_state(state, fid) or _kept_by_sibling(
            state, fid, known_ids, has_unreadable_sibling
        ):
            superseded.pop(fid)
            changes += 1
    return changes


def _strip_id_candidate(
    plan: PlanModel,
    state: StateModel,
    fid: object,
    *,
    known_ids: set[str] | None,
    has_unreadable_sibling: bool,
) -> bool:
    if not isinstance(fid, str) or not fid:
        return False
    if _kept_by_sibling(state, fid, known_ids, has_unreadable_sibling):
        return False
    if _has_durable_skip(plan, fid) and issue_exists_in_state(state, fid):
        return False
    return True


def collect_superseded_strip_ids(
    plan: PlanModel,
    state: StateModel,
    *,
    known_ids: set[str] | None,
    has_unreadable_sibling: bool,
) -> set[str]:
    superseded = coerce_mapping(plan["superseded"])
    strip_ids = {
        fid
        for fid in superseded
        if _strip_id_candidate(
            plan,
            state,
            fid,
            known_ids=known_ids,
            has_unreadable_sibling=has_unreadable_sibling,
        )
    }
    issues_map = work_items_of(state) or coerce_mapping(state.get("issues"))
    return {
        fid for fid in strip_ids if not _issue_alive_in_map(issues_map, fid)
    }


def _strip_queue_order(plan: PlanModel, strip_ids: set[str]) -> int:
    order = coerce_sequence(plan["queue_order"])
    kept_order = [fid for fid in order if fid not in strip_ids]
    removed = len(order) - len(kept_order)
    if not removed:
        return 0
    order[:] = kept_order
    return removed


def _strip_skipped(plan: PlanModel, strip_ids: set[str]) -> int:
    skipped = coerce_mapping(plan["skipped"])
    changes = 0
    for fid in list(skipped):
        if fid in strip_ids:
            skipped.pop(fid, None)
            changes += 1
    return changes


def _strip_promoted(plan: PlanModel, strip_ids: set[str]) -> int:
    before = len(coerce_sequence(plan["promoted_ids"]))
    prune_promoted_ids(plan, strip_ids)
    return max(0, before - len(coerce_sequence(plan["promoted_ids"])))


def _strip_cluster_references(
    cluster: dict[str, Any], strip_ids: set[str]
) -> int:
    changes = 0
    issue_ids = coerce_sequence(cluster.get("issue_ids"))
    kept_issue_ids = [fid for fid in issue_ids if fid not in strip_ids]
    if len(kept_issue_ids) != len(issue_ids):
        changes += len(issue_ids) - len(kept_issue_ids)
        cluster["issue_ids"] = kept_issue_ids
    for step in coerce_sequence(cluster.get("action_steps")):
        if not isinstance(step, dict):
            continue
        refs = coerce_sequence(step.get("issue_refs"))
        kept_refs = [fid for fid in refs if fid not in strip_ids]
        if len(kept_refs) != len(refs):
            changes += len(refs) - len(kept_refs)
            step["issue_refs"] = kept_refs
    return changes


def _clear_override_clusters(plan: PlanModel, strip_ids: set[str]) -> int:
    overrides = coerce_mapping(plan["overrides"])
    changes = 0
    for fid in strip_ids:
        override = overrides.get(fid)
        if override and override.get("cluster"):
            override["cluster"] = None
            changes += 1
    return changes


def strip_superseded_action_references(
    plan: PlanModel, strip_ids: set[str]
) -> int:
    changes = _strip_queue_order(plan, strip_ids)
    changes += _strip_skipped(plan, strip_ids)
    changes += _strip_promoted(plan, strip_ids)
    for cluster in coerce_mapping(plan["clusters"]).values():
        changes += _strip_cluster_references(cluster, strip_ids)
    changes += _clear_override_clusters(plan, strip_ids)
    return changes


def _restorable_members(
    members: list[str],
    current_set: set[str],
    state: StateModel,
    *,
    known_ids: set[str] | None,
    has_unreadable_sibling: bool,
) -> list[str]:
    return [
        fid
        for fid in members
        if fid not in current_set
        and _kept_by_sibling(state, fid, known_ids, has_unreadable_sibling)
    ]


def _merge_cluster_members(
    members: list[str], current: list[str], restored: list[str]
) -> list[str]:
    current_set = set(current)
    restored_set = set(restored)
    merged = [fid for fid in members if fid in current_set or fid in restored_set]
    merged_set = set(merged)
    merged.extend(fid for fid in dict.fromkeys(current) if fid not in merged_set)
    return merged


def restore_cluster_membership(
    plan: PlanModel,
    state: StateModel,
    *,
    name: str,
    cluster: dict[str, Any],
    members: list[str],
    superseded: dict[str, Any],
    known_ids: set[str] | None,
    has_unreadable_sibling: bool,
) -> int:
    """Re-attach one snapshot's sibling-kept members and log cluster_add."""
    if cluster.get("auto"):
        return 0
    raw_ids = coerce_sequence(cluster.get("issue_ids"))
    current = [fid for fid in raw_ids if isinstance(fid, str)]
    restored = _restorable_members(
        members,
        set(current),
        state,
        known_ids=known_ids,
        has_unreadable_sibling=has_unreadable_sibling,
    )
    if not restored:
        return 0
    cluster["issue_ids"] = _merge_cluster_members(members, current, restored)
    for fid in restored:
        superseded.pop(fid, None)
        append_log_entry(
            plan,
            "cluster_add",
            issue_ids=[fid],
            cluster_name=name,
            actor="system",
            detail={"reason": "sibling-owned member kept"},
        )
    return len(restored)
