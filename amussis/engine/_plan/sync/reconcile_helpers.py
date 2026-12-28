"""Helpers for post-scan plan reconciliation."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.enums import Status
from amussis.engine._plan.operations.cluster.semantics import (
    EXECUTION_STATUS_DONE,
    infer_cluster_execution_status,
)
from amussis.engine._plan.operations.cluster_ops import add_to_cluster
from amussis.engine._plan.operations.meta import append_log_entry
from amussis.engine._plan.operations.skip import resurface_stale_skips
from amussis.engine._plan.operations.workflow_resolution import lifecycle_scan_count
from amussis.engine._plan.policy.stale import id_kept_from_other_language
from amussis.engine._plan.sync.reconcile_core import (
    _ALIVE_STATUSES,
    _has_durable_skip,
    ReconcileResult,
)
from amussis.engine.contracts.plan_types import EPIC_PREFIX, PlanModel
from amussis.engine.contracts.state_reads import work_items_of
from amussis.engine.contracts.state_types import StateModel


def _issue_absence_evidenced(
    issue: object, scan_evidenced_kinds: frozenset[str]
) -> bool:
    status = coerce_mapping(issue).get("status")
    if status == Status.AUTO_RESOLVED:
        return (
            coerce_mapping(issue).get("resolution_kind")
            in scan_evidenced_kinds
        )
    return status in (Status.FIXED, Status.FALSE_POSITIVE, Status.WONTFIX)


def _has_live_supersession_target(
    plan: PlanModel, issues: dict, fid: str
) -> bool:
    entry = coerce_mapping(plan["superseded"]).get(fid)
    if not isinstance(entry, dict):
        return False
    targets = [
        entry.get("remapped_to"),
        *coerce_sequence(entry.get("candidates")),
    ]
    for target in targets:
        if not isinstance(target, str) or target not in issues:
            continue
        if coerce_mapping(issues[target]).get("status") in _ALIVE_STATUSES:
            return True
    return False


def member_absence_evidenced(
    plan: PlanModel,
    state: StateModel,
    fid: str,
    *,
    known_ids: set[str] | None,
    has_unreadable_sibling: bool,
    scan_evidenced_kinds: frozenset[str],
) -> bool:
    issues = work_items_of(state) or coerce_mapping(state.get("issues"))
    issue = issues.get(fid)
    if issue is not None:
        return _issue_absence_evidenced(issue, scan_evidenced_kinds)
    if _has_live_supersession_target(plan, issues, fid):
        return True
    return (
        known_ids is not None
        and fid not in known_ids
        and not has_unreadable_sibling
    )


def _reattach_superseded_member(
    plan: PlanModel,
    clusters: dict,
    fid: str,
    entry: dict,
) -> None:
    origin = entry.get("origin_cluster")
    if not isinstance(origin, str) or origin not in clusters:
        return
    cluster = clusters[origin]
    if cluster.get("auto"):
        return
    if fid in coerce_sequence(cluster.get("issue_ids")):
        return
    was_done = infer_cluster_execution_status(cluster) == EXECUTION_STATUS_DONE
    add_to_cluster(plan, origin, [fid])
    if was_done:
        # ``add_to_cluster`` reactivates done clusters; here the
        # shared sync owns the reactivation record, so undo the flip
        # and let it fire with its ``cluster_reactivated`` log entry.
        cluster["execution_status"] = EXECUTION_STATUS_DONE
    # Log the re-attachment: the supersession strip wrote a
    # system ``cluster_remove``; without a later ``cluster_add`` the
    # next load-time replay would strip the restored member again.
    append_log_entry(
        plan,
        "cluster_add",
        issue_ids=[fid],
        cluster_name=origin,
        actor="system",
        detail={"reason": "superseded issue reappeared"},
    )


def restore_reappeared_superseded_ids(
    plan: PlanModel,
    state: StateModel,
    *,
    result: ReconcileResult,
) -> None:
    superseded = coerce_mapping(plan["superseded"])
    if not superseded:
        return
    clusters = coerce_mapping(plan["clusters"])
    issues = work_items_of(state) or coerce_mapping(state.get("issues"))
    for fid in list(superseded):
        if _has_durable_skip(plan, fid):
            continue
        entry = superseded.get(fid)
        if not isinstance(entry, dict):
            continue
        issue = issues.get(fid)
        if issue is None or issue.get("status") not in _ALIVE_STATUSES:
            continue
        superseded.pop(fid, None)
        result.restored_ids.append(fid)
        result.changes += 1
        _reattach_superseded_member(plan, clusters, fid, entry)


def _is_semantic_correction_false_positive(
    issue: Mapping[str, Any] | None,
) -> bool:
    if not issue:
        return False
    attestation = coerce_mapping(issue.get("resolution_attestation"))
    return (
        issue.get("status") == Status.FALSE_POSITIVE
        and isinstance(attestation, dict)
        and attestation.get("kind") == "detector_semantic_correction"
    )


def purge_semantic_correction_uncommitted(
    plan: PlanModel,
    state: StateModel,
    *,
    result: ReconcileResult,
) -> None:
    issues = work_items_of(state) or coerce_mapping(state.get("issues"))
    uncommitted = coerce_sequence(plan["uncommitted_issues"])
    retained: list[str] = []
    removed = 0
    for issue_id in uncommitted:
        if _is_semantic_correction_false_positive(issues.get(issue_id)):
            removed += 1
            continue
        retained.append(issue_id)
    if removed:
        plan["uncommitted_issues"] = retained
        result.changes += removed


def pre_normalize_cluster_members(
    plan: PlanModel, raw_members: dict[str, list[str]] | None
) -> dict[str, list[str]]:
    if raw_members is not None:
        return {
            name: list(members) for name, members in raw_members.items()
        }
    return {
        name: [
            fid
            for fid in coerce_sequence(cluster.get("issue_ids"))
            if isinstance(fid, str)
        ]
        for name, cluster in coerce_mapping(plan.get("clusters")).items()
        if isinstance(cluster, dict)
    }


def _superseded_origin_cluster(plan: PlanModel, entry: dict) -> str | None:
    origin = entry.get("origin_cluster")
    if not isinstance(origin, str) or not origin:
        return None
    cluster = coerce_mapping(plan.get("clusters")).get(origin)
    if not isinstance(cluster, dict) or cluster.get("auto"):
        return None
    return origin


def seed_superseded_origin_members(
    plan: PlanModel,
    state: StateModel,
    pre_normalize_members: dict[str, list[str]],
    *,
    known_ids: set[str] | None,
    has_unreadable_sibling: bool,
) -> None:
    # Seed from superseded entries that recorded their origin cluster:
    # normalization strips superseded ids from cluster memberships, so
    # the raw snapshot or tombstone origin is the only remaining proof.
    for fid, entry in coerce_mapping(plan.get("superseded")).items():
        if not isinstance(fid, str) or not isinstance(entry, dict):
            continue
        origin = _superseded_origin_cluster(plan, entry)
        if origin is None:
            continue
        if not id_kept_from_other_language(
            state,
            fid,
            known_ids=known_ids,
            has_unreadable_sibling=has_unreadable_sibling,
        ):
            continue
        members = pre_normalize_members.setdefault(origin, [])
        if fid not in members:
            members.append(fid)


def cluster_pre_members(plan: PlanModel) -> dict[str, list[str]]:
    clusters = coerce_mapping(plan["clusters"])
    return {
        name: [
            fid
            for fid in coerce_sequence(cluster.get("issue_ids"))
            if isinstance(fid, str)
        ]
        for name, cluster in clusters.items()
        if not name.startswith(EPIC_PREFIX)
    }


def resurface_stale_skips_into_state(
    plan: PlanModel, state: StateModel, *, result: ReconcileResult
) -> None:
    # Resurface BEFORE the cluster sync: a resurfaced member flips
    # deferred -> open here, so the shared sync below reactivates its
    # done cluster in this same scan instead of the next one.
    # Folded count: a measurement must not age a skip past its threshold.
    scan_count = lifecycle_scan_count(state)
    resurfaced = resurface_stale_skips(plan, scan_count)
    if not resurfaced:
        return
    result.resurfaced = resurfaced
    result.changes += len(resurfaced)
    issues = work_items_of(state) or coerce_mapping(state.get("issues"))
    for fid in resurfaced:
        issue = issues.get(fid)
        if issue and issue.get("status") == Status.DEFERRED:
            issue["status"] = Status.OPEN
