"""Post-scan reconciliation door: orchestration + status restoration halves."""

from __future__ import annotations

from datetime import UTC, datetime

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.enums import Status
from amussis.engine._plan.operations.cluster.semantics import (
    EXECUTION_STATUS_DONE,
    infer_cluster_execution_status,
)
from amussis.engine._plan.operations.cluster_ops import add_to_cluster, sync_manual_cluster_statuses
from amussis.engine._plan.operations.lifecycle import clear_focus_if_cluster_empty
from amussis.engine._plan.operations.workflow_resolution import lifecycle_scan_count
from amussis.engine._plan.operations.meta import append_log_entry
from amussis.engine._plan.operations.skip import resurface_stale_skips
from amussis.engine._plan.policy.stale import id_kept_from_other_language
from amussis.engine.contracts.plan_types import EPIC_PREFIX, PlanModel
from amussis.engine._plan.schema.skip_policy import skip_kind_state_status
from amussis.engine._plan.schema import ensure_plan_defaults
from amussis.engine._plan.sync.reconcile_core import (
    ReconcileResult,
    _ALIVE_STATUSES,
    _has_durable_skip,
    _is_issue_alive,
    _prune_existing_superseded_references,
    _prune_old_superseded,
    _referenced_plan_issue_ids,
    _restore_sibling_kept_memberships,
    _supersede_dead_references,
    _supersede_nonactionable_action_references,
)
from amussis.engine._plan.triage.protection import clear_protected_triage_artifacts
from amussis.engine.contracts.issues import utc_now
from amussis.engine.contracts.state_reads import work_items_of
from amussis.engine.contracts.state_types import StateModel
from amussis.engine._state.schema import ensure_state_defaults
# Verified tree-evidence kinds whose stamp evidences a member's absence.
# Mirrors ``VERIFIED_RESOLUTION_KINDS`` in ``engine/_scoring/policy/core.py``
# (kept literal: importing the private scoring package here would add a
# facade-bypass pair the ratchet only allows to shrink).
_SCAN_EVIDENCED_KINDS = frozenset(
    {"file_deleted", "zone_policy", "excluded", "scan_absent", "lang_absent"}
)


def _member_absence_evidenced(
    plan: PlanModel,
    state: StateModel,
    fid: str,
    *,
    known_ids: set[str] | None,
    has_unreadable_sibling: bool,
) -> bool:
    """Whether a stripped member's absence carries scan evidence.

    A member still in state evidences its absence when a person resolved
    it (fixed / false_positive / wontfix) or the merge stamped a verified
    tree-evidence kind. A member absent from state evidences its absence
    when its supersession points at a live record, or the caller
    established the cross-state union (``known_ids``) with every sibling
    readable — absence from every readable state is then scan-verified,
    including a load-repair drop. Without that union (or with an
    unreadable sibling), and with no live supersession target, absence
    alone is not evidence; an unverified resolution kind also needs an
    explicit disposition before the cluster may complete.
    """
    issues = work_items_of(state) or coerce_mapping(state.get("issues"))
    issue = issues.get(fid)
    if issue is not None:
        status = coerce_mapping(issue).get("status")
        if status == Status.AUTO_RESOLVED:
            return (
                coerce_mapping(issue).get("resolution_kind")
                in _SCAN_EVIDENCED_KINDS
            )
        return status in (Status.FIXED, Status.FALSE_POSITIVE, Status.WONTFIX)
    entry = coerce_mapping(plan["superseded"]).get(fid)
    if isinstance(entry, dict):
        targets = [
            entry.get("remapped_to"),
            *coerce_sequence(entry.get("candidates")),
        ]
        for target in targets:
            if not isinstance(target, str) or target not in issues:
                continue
            if coerce_mapping(issues[target]).get("status") in _ALIVE_STATUSES:
                return True
    return (
        known_ids is not None
        and fid not in known_ids
        and not has_unreadable_sibling
    )


def _complete_empty_manual_clusters(
    plan: PlanModel,
    state: StateModel,
    *,
    pre_members: dict[str, list[str]],
    known_ids: set[str] | None,
    has_unreadable_sibling: bool,
    result: ReconcileResult,
) -> None:
    clusters = coerce_mapping(plan["clusters"])
    for name, members in pre_members.items():
        if not members:
            continue
        cluster = clusters.get(name)
        if cluster is None or len(coerce_sequence(cluster.get("issue_ids"))) != 0:
            continue
        if not all(
            _member_absence_evidenced(
                plan,
                state,
                fid,
                known_ids=known_ids,
                has_unreadable_sibling=has_unreadable_sibling,
            )
            for fid in members
        ):
            continue
        result.clusters_completed.append(name)
        cluster["execution_status"] = EXECUTION_STATUS_DONE
        append_log_entry(
            plan,
            "cluster_done",
            issue_ids=[],
            cluster_name=name,
            actor="system",
            detail={"reason": "cluster members no longer actionable in state"},
        )
        result.changes += 1


def _sync_cluster_statuses(
    plan: PlanModel,
    state: StateModel,
    *,
    result: ReconcileResult,
) -> None:
    """Sync manual-cluster execution status via the shared write-door rule.

    One call per reconcile (after epic membership is final): active
    clusters with all members resolved complete; done clusters with
    genuinely open members reactivate. Epic clusters are excluded here —
    ``_reconcile_epic_clusters`` owns their membership and status.
    """
    completed, reactivated = sync_manual_cluster_statuses(plan, state)
    result.clusters_completed.extend(completed)
    result.clusters_reactivated.extend(reactivated)
    result.changes += len(completed) + len(reactivated)


def _restore_reappeared_superseded_ids(
    plan: PlanModel,
    state: StateModel,
    *,
    result: ReconcileResult,
) -> None:
    """Un-supersede non-durable superseded issues that are actionable again.

    A scan merge reopens previously resolved issues when they reappear, but
    the supersession recorded at resolve time lingers and its membership
    was stripped from the plan, so a reappeared issue would stay detached
    from its cluster forever. Alive-again non-durable ids are un-superseded
    and re-attached to their original (non-epic) cluster; durable skips
    keep their deliberate disposition and are never restored here.
    """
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
        origin = entry.get("origin_cluster")
        if not isinstance(origin, str) or origin not in clusters:
            continue
        cluster = clusters[origin]
        if cluster.get("auto"):
            continue
        if fid in coerce_sequence(cluster.get("issue_ids")):
            continue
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



def _reconcile_epic_clusters(
    plan: PlanModel,
    state: StateModel,
    *,
    result: ReconcileResult,
    known_ids: set[str] | None = None,
    has_unreadable_sibling: bool = False,
) -> None:
    clusters = coerce_mapping(plan["clusters"])
    epic_names_to_delete: list[str] = []
    for name, cluster in list(clusters.items()):
        if not name.startswith(EPIC_PREFIX):
            continue
        issue_ids = coerce_sequence(cluster.get("issue_ids"))
        alive_ids = [
            fid
            for fid in issue_ids
            if _is_issue_alive(state, fid)
            or id_kept_from_other_language(
                state,
                fid,
                known_ids=known_ids,
                has_unreadable_sibling=has_unreadable_sibling,
            )
        ]
        if alive_ids != issue_ids:
            cluster["issue_ids"] = alive_ids
            result.changes += 1
        if not alive_ids:
            epic_names_to_delete.append(name)
    for name in epic_names_to_delete:
        clusters.pop(name, None)
        result.changes += 1


def active_false_positive_skip_ids(plan: PlanModel) -> frozenset[str]:
    """Return exact skips that scan reconciliation will restore as false positives.

    Only temporary skips expire via review_after. Explicit false-positive
    skips remain active until removed or superseded.
    """
    superseded = coerce_mapping(plan["superseded"])
    return frozenset(
        issue_id
        for issue_id, entry in coerce_mapping(plan["skipped"]).items()
        if issue_id not in superseded
        and isinstance(entry, dict)
        and entry.get("kind") == "false_positive"
    )


def _sync_skipped_issue_statuses(plan: PlanModel, state: StateModel) -> None:
    """Sync state status for skipped issues that are still 'open'.

    Ensures state is authoritative: temporary → deferred, triaged_out → triaged_out.
    Runs on every reconcile so existing data gets migrated on next scan.
    """
    skipped = coerce_mapping(plan["skipped"])
    issues = work_items_of(state) or coerce_mapping(state.get("issues"))
    for fid, entry in skipped.items():
        issue = issues.get(fid)
        if issue is None or issue.get("status") != Status.OPEN:
            continue
        kind = str(entry.get("kind", ""))
        target_status = skip_kind_state_status(kind)
        if target_status and target_status != Status.OPEN:
            coerce_mapping(issue)["status"] = target_status


def _purge_semantic_correction_uncommitted(
    plan: PlanModel,
    state: StateModel,
    *,
    result: ReconcileResult,
) -> None:
    """Drop system-invalidated findings from the pending commit ledger."""

    issues = work_items_of(state) or coerce_mapping(state.get("issues"))
    uncommitted = coerce_sequence(plan["uncommitted_issues"])
    retained: list[str] = []
    removed = 0
    for issue_id in uncommitted:
        issue = issues.get(issue_id)
        attestation = coerce_mapping(issue.get("resolution_attestation")) if issue else {}
        if (
            issue
            and issue.get("status") == Status.FALSE_POSITIVE
            and isinstance(attestation, dict)
            and attestation.get("kind") == "detector_semantic_correction"
        ):
            removed += 1
            continue
        retained.append(issue_id)
    if removed:
        plan["uncommitted_issues"] = retained
        result.changes += removed



def reconcile_plan_after_scan(
    plan: PlanModel,
    state: StateModel,
    *,
    known_ids: set[str] | None = None,
    has_unreadable_sibling: bool = False,
    raw_members: dict[str, list[str]] | None = None,
) -> ReconcileResult:
    """Reconcile plan against current state after a scan.

    Finds IDs referenced in the plan that no longer exist or are no longer
    open, moves them to superseded, and prunes old superseded entries.

    ``known_ids`` is the union of issue ids across the scanned state and its
    sibling per-language state files (one plan document is shared by every
    language). When provided, an id absent from ``state`` that is known in
    any other language's state — or, when ``has_unreadable_sibling`` is set,
    that may belong to a state that could not be parsed — is kept everywhere
    it is referenced instead of being superseded. Ids absent from every
    readable state are still superseded. Omit both for single-state callers
    (legacy behavior).
    """
    # Snapshot memberships before normalization: superseded ids are
    # stripped there, ahead of every known_ids guard below. Production
    # callers pass the raw on-disk map because load normalization already
    # stripped them from the live plan.
    if raw_members is not None:
        pre_normalize_members = {
            name: list(members) for name, members in raw_members.items()
        }
    else:
        pre_normalize_members = {
            name: [
                fid
                for fid in coerce_sequence(cluster.get("issue_ids"))
                if isinstance(fid, str)
            ]
            for name, cluster in coerce_mapping(plan.get("clusters")).items()
            if isinstance(cluster, dict)
        }
    ensure_plan_defaults(plan)
    ensure_state_defaults(state)
    # Seed from superseded entries that recorded their origin cluster:
    # normalization strips superseded ids from cluster memberships, so
    # the raw snapshot or tombstone origin is the only remaining proof.
    for fid, entry in coerce_mapping(plan.get("superseded")).items():
        if not isinstance(fid, str) or not isinstance(entry, dict):
            continue
        origin = entry.get("origin_cluster")
        if not isinstance(origin, str) or not origin:
            continue
        cluster = coerce_mapping(plan.get("clusters")).get(origin)
        if not isinstance(cluster, dict) or cluster.get("auto"):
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
    clear_protected_triage_artifacts(plan, state)
    result = ReconcileResult()
    now = utc_now()
    now_dt = datetime.now(UTC)

    _prune_existing_superseded_references(
        plan,
        state,
        result=result,
        known_ids=known_ids,
        has_unreadable_sibling=has_unreadable_sibling,
    )
    _restore_sibling_kept_memberships(
        plan,
        state,
        snapshot=pre_normalize_members,
        known_ids=known_ids,
        has_unreadable_sibling=has_unreadable_sibling,
        result=result,
    )
    referenced_ids = _referenced_plan_issue_ids(plan)

    clusters = coerce_mapping(plan["clusters"])
    pre_members: dict[str, list[str]] = {
        name: [
            fid
            for fid in coerce_sequence(cluster.get("issue_ids"))
            if isinstance(fid, str)
        ]
        for name, cluster in clusters.items()
        if not name.startswith(EPIC_PREFIX)
    }

    _sync_skipped_issue_statuses(plan, state)
    _purge_semantic_correction_uncommitted(plan, state, result=result)

    _supersede_dead_references(
        plan,
        state,
        referenced_ids=referenced_ids,
        now=now,
        result=result,
        known_ids=known_ids,
        has_unreadable_sibling=has_unreadable_sibling,
    )
    _supersede_nonactionable_action_references(
        plan,
        state,
        now=now,
        result=result,
    )
    _restore_reappeared_superseded_ids(plan, state, result=result)

    # Resurface BEFORE the cluster sync: a resurfaced member flips
    # deferred -> open here, so the shared sync below reactivates its
    # done cluster in this same scan instead of the next one.
    # Folded count: a measurement must not age a skip past its threshold.
    scan_count = lifecycle_scan_count(state)
    resurfaced = resurface_stale_skips(plan, scan_count)
    if resurfaced:
        result.resurfaced = resurfaced
        result.changes += len(resurfaced)
        issues = work_items_of(state) or coerce_mapping(state.get("issues"))
        for fid in resurfaced:
            issue = issues.get(fid)
            if issue and issue.get("status") == Status.DEFERRED:
                issue["status"] = Status.OPEN

    _complete_empty_manual_clusters(
        plan,
        state,
        pre_members=pre_members,
        known_ids=known_ids,
        has_unreadable_sibling=has_unreadable_sibling,
        result=result,
    )
    _reconcile_epic_clusters(
        plan,
        state,
        result=result,
        known_ids=known_ids,
        has_unreadable_sibling=has_unreadable_sibling,
    )
    # One shared sync handles both completion and reactivation after epic
    # membership is final (see _sync_cluster_statuses).
    _sync_cluster_statuses(plan, state, result=result)

    clear_focus_if_cluster_empty(plan)

    pruned = _prune_old_superseded(plan, now_dt)
    result.pruned = pruned
    result.changes += len(pruned)

    if result.changes > 0:
        append_log_entry(
            plan,
            "reconcile",
            issue_ids=result.superseded,
            actor="system",
            detail={
                "superseded_count": len(result.superseded),
                "pruned_count": len(result.pruned),
                "resurfaced_count": len(result.resurfaced),
                "clusters_completed_count": len(result.clusters_completed),
                "clusters_reactivated_count": len(result.clusters_reactivated),
                "restored_count": len(result.restored_ids),
            },
        )

    return result

__all__ = [
    "ReconcileResult",
    "reconcile_plan_after_scan",
    "active_false_positive_skip_ids",
]
