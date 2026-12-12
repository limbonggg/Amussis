"""Post-scan reconciliation for stale or disappeared issue references."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.enums import Status
from amussis.engine.contracts.plan_annotations import get_issue_note
from amussis.engine._plan.cluster_semantics import (
    EXECUTION_STATUS_DONE,
    infer_cluster_execution_status,
)
from amussis.engine._plan.constants import SYNTHETIC_PREFIXES
from amussis.engine._plan.operations.cluster import (
    add_to_cluster,
    sync_manual_cluster_statuses,
)
from amussis.engine._plan.operations.lifecycle import clear_focus_if_cluster_empty
from amussis.engine._plan.operations.meta import append_log_entry
from amussis.engine._plan.operations.skip import resurface_stale_skips
from amussis.engine._plan.policy.stale import (
    id_kept_from_other_language,
    issue_exists_in_state,
)
from amussis.engine._plan.promoted_ids import prune_promoted_ids
from amussis.engine.contracts.plan_types import (
    EPIC_PREFIX,
    PlanModel,
    SupersededEntry,
)
from amussis.engine._plan.schema import ensure_plan_defaults
from amussis.engine._plan.skip_policy import skip_kind_state_status
from amussis.engine._plan.triage.protection import clear_protected_triage_artifacts
from amussis.engine.contracts.issues import utc_now
from amussis.engine.contracts.state_reads import work_items_of
from amussis.engine.contracts.state_types import StateModel
from amussis.engine._state.schema import ensure_state_defaults

SUPERSEDED_TTL_DAYS = 90


@dataclass
class ReconcileResult:
    """Summary of changes made during reconciliation."""

    superseded: list[str] = field(default_factory=list)
    pruned: list[str] = field(default_factory=list)
    resurfaced: list[str] = field(default_factory=list)
    clusters_completed: list[str] = field(default_factory=list)
    clusters_reactivated: list[str] = field(default_factory=list)
    restored_ids: list[str] = field(default_factory=list)
    changes: int = 0


def _find_candidates(
    state: StateModel, detector: str, file: str
) -> list[str]:
    """Find alive issues that could be remaps for a disappeared issue."""
    candidates: list[str] = []
    for fid, issue in (work_items_of(state) or coerce_mapping(state.get("issues"))).items():
        if issue.get("status") not in _ALIVE_STATUSES:
            continue
        if issue.get("detector") == detector and issue.get("file") == file:
            candidates.append(fid)
    return candidates


_ALIVE_STATUSES = frozenset({Status.OPEN, Status.DEFERRED, Status.TRIAGED_OUT})


def _is_issue_alive(state: StateModel, issue_id: str) -> bool:
    """Return True if the issue exists and is actionable (open/deferred/triaged_out)."""
    issue = (work_items_of(state) or coerce_mapping(state.get("issues"))).get(issue_id)
    if issue is None:
        return False
    return issue.get("status") in _ALIVE_STATUSES


def _has_durable_skip(plan: PlanModel, issue_id: str) -> bool:
    entry = coerce_mapping(plan["skipped"]).get(issue_id, {})
    return skip_kind_state_status(str(entry.get("kind", ""))) in {
        Status.FALSE_POSITIVE, Status.WONTFIX,
    }


def _remove_action_references(plan: PlanModel, issue_id: str, now: str) -> None:
    """Detach completed work without discarding its deliberate disposition.

    Every cluster membership stripped here gets a matching system
    ``cluster_remove`` execution-log entry (Q1): load-time log replay
    rebuilds membership from later history, so a strip without a log
    entry is undone by the next ``ensure_plan_defaults``. The durable
    skip entry itself is never touched here — ``_supersede_id`` owns
    the (non-durable) skip pop, and durable dispositions survive.
    """
    order = coerce_sequence(plan["queue_order"])
    if issue_id in order:
        order.remove(issue_id)
    prune_promoted_ids(plan, {issue_id})
    for name, cluster in coerce_mapping(plan["clusters"]).items():
        ids = coerce_sequence(cluster.get("issue_ids"))
        if issue_id in ids:
            ids.remove(issue_id)
            append_log_entry(
                plan,
                "cluster_remove",
                issue_ids=[issue_id],
                cluster_name=name,
                actor="system",
                detail={"reason": "scan supersession"},
            )
        for step in coerce_sequence(cluster.get("action_steps")):
            if isinstance(step, dict):
                refs = coerce_sequence(step.get("issue_refs"))
                step["issue_refs"] = [fid for fid in refs if fid != issue_id]
    override = coerce_mapping(plan["overrides"]).get(issue_id)
    if override and override.get("cluster"):
        override["cluster"] = None
        override["updated_at"] = now


def _origin_cluster_of(plan: PlanModel, issue_id: str) -> str | None:
    """Return the manual cluster currently holding ``issue_id``, if any.

    Captured before ``_remove_action_references`` strips membership so a
    later reactivation round trip can re-attach the reappeared issue to its
    original cluster. Only manual clusters qualify: auto clusters own their
    membership and execution status through auto-cluster sync. Epic
    clusters DO qualify for the origin record (Q15): their membership is
    rebuilt by epic reconciliation from alive issues, but the origin
    capture is the audit trail that lets a reappeared member's placement
    be recovered. Restoration still refuses epic targets (see
    ``_restore_reappeared_superseded_ids``).
    """
    clusters = coerce_mapping(plan["clusters"])
    for name, cluster in clusters.items():
        if cluster.get("auto"):
            continue
        if issue_id in coerce_sequence(cluster.get("issue_ids")):
            return name
    override = coerce_mapping(plan["overrides"]).get(issue_id)
    if isinstance(override, dict):
        origin = override.get("cluster")
        if not isinstance(origin, str) or not origin:
            return None
        cluster = clusters.get(origin)
        if cluster is None or cluster.get("auto"):
            return None
        return origin
    return None


def _supersede_id(
    plan: PlanModel,
    state: StateModel,
    issue_id: str,
    now: str,
) -> bool:
    """Move a disappeared issue to superseded. Returns True if changed.

    A durable skip (permanent / false_positive) is inert: it is a
    deliberate user completion act, and supersession must never pop it
    or write a superseded record over it (Q5). Callers that already
    detached action references for a durable skip keep the skip entry —
    only the queue/cluster placement is removed, the judgment stays.
    """
    if _has_durable_skip(plan, issue_id):
        return False
    issue = (work_items_of(state) or coerce_mapping(state.get("issues"))).get(issue_id)
    detector = ""
    file = ""
    summary = ""
    if issue:
        detector = issue.get("detector", "")
        file = issue.get("file", "")
        summary = issue.get("summary", "")

    candidates = _find_candidates(state, detector, file) if detector else []
    candidates = [c for c in candidates if c != issue_id]

    origin_cluster = _origin_cluster_of(plan, issue_id)

    entry: SupersededEntry = {
        "original_id": issue_id,
        "original_detector": detector,
        "original_file": file,
        "original_summary": summary,
        "status": "superseded",
        "superseded_at": now,
        "remapped_to": None,
        "candidates": candidates[:5],
    }
    if origin_cluster is not None:
        entry["origin_cluster"] = origin_cluster

    override_note = get_issue_note(plan, issue_id)
    if override_note:
        entry["note"] = override_note

    plan["superseded"][issue_id] = entry

    _remove_action_references(plan, issue_id, now)
    # Only non-durable skips reach here (guarded above): supersession
    # pops the temporary skip bookkeeping together with the record.
    coerce_mapping(plan["skipped"]).pop(issue_id, None)

    return True


def _prune_old_superseded(plan: PlanModel, now_dt: datetime) -> list[str]:
    """Remove superseded entries older than TTL. Returns pruned IDs."""
    superseded = coerce_mapping(plan["superseded"])
    cutoff = now_dt - timedelta(days=SUPERSEDED_TTL_DAYS)
    to_prune: list[str] = []

    for fid, entry in superseded.items():
        ts = entry.get("superseded_at", "")
        try:
            entry_dt = datetime.fromisoformat(ts)
            if entry_dt.tzinfo is None:
                entry_dt = entry_dt.replace(tzinfo=UTC)
            if entry_dt < cutoff:
                to_prune.append(fid)
        except (ValueError, TypeError):
            to_prune.append(fid)

    for fid in to_prune:
        superseded.pop(fid, None)
        coerce_mapping(plan["overrides"]).pop(fid, None)

    return to_prune


def _referenced_plan_issue_ids(plan: PlanModel) -> set[str]:
    referenced_ids: set[str] = set()
    referenced_ids.update(coerce_sequence(plan["queue_order"]))
    referenced_ids.update(coerce_mapping(plan["skipped"]).keys())
    referenced_ids.update(coerce_mapping(plan["overrides"]).keys())
    for cluster in coerce_mapping(plan["clusters"]).values():
        referenced_ids.update(coerce_sequence(cluster.get("issue_ids")))
    already_superseded = set(coerce_mapping(plan["superseded"]).keys())
    return {
        fid for fid in referenced_ids - already_superseded
        if not any(fid.startswith(prefix) for prefix in SYNTHETIC_PREFIXES)
    }


def _prune_existing_superseded_references(
    plan: PlanModel,
    state: StateModel,
    *,
    result: ReconcileResult,
    known_ids: set[str] | None = None,
    has_unreadable_sibling: bool = False,
) -> None:
    superseded = coerce_mapping(plan["superseded"])
    for fid in list(superseded):
        if not _has_durable_skip(plan, fid):
            continue
        if issue_exists_in_state(state, fid) or id_kept_from_other_language(
            state,
            fid,
            known_ids=known_ids,
            has_unreadable_sibling=has_unreadable_sibling,
        ):
            superseded.pop(fid)
            result.changes += 1
    superseded_ids = {
        fid for fid in coerce_mapping(plan["superseded"])
        if isinstance(fid, str) and fid and not _has_durable_skip(plan, fid)
    }
    # Dead-everywhere tombstones: an id absent from this state and not
    # owned by any sibling drops its skip bookkeeping with the tombstone
    # (the deliberate disposition has nothing left to protect), while
    # the tombstone record itself is kept as audit. Durable skips for
    # ids alive or possibly alive elsewhere stay inert (Q5).
    for fid in list(coerce_mapping(plan["superseded"])):
        if not (isinstance(fid, str) and fid and _has_durable_skip(plan, fid)):
            continue
        if issue_exists_in_state(state, fid):
            continue
        if id_kept_from_other_language(
            state,
            fid,
            known_ids=known_ids,
            has_unreadable_sibling=has_unreadable_sibling,
        ):
            continue
        superseded_ids.add(fid)
    # Q16 compounding: an id that is actionable again in state will be
    # restored below — its skip bookkeeping must survive this prune so
    # ``resurface`` can own the expiry decision in the same scan. Keep
    # such ids out of the strip set entirely.
    issues_map = work_items_of(state) or coerce_mapping(state.get("issues"))
    superseded_ids = {
        fid
        for fid in superseded_ids
        if not (
            isinstance(issues_map.get(fid), dict)
            and issues_map[fid].get("status") in _ALIVE_STATUSES
        )
    }
    if not superseded_ids:
        return

    changes = 0
    order = coerce_sequence(plan["queue_order"])
    kept_order = [fid for fid in order if fid not in superseded_ids]
    if len(kept_order) != len(order):
        changes += len(order) - len(kept_order)
        order[:] = kept_order

    skipped = coerce_mapping(plan["skipped"])
    for fid in list(skipped):
        # Every id in the strip set drops its skip bookkeeping with the
        # record. Durable skips for alive/unknown ids never enter the
        # set (Q5); dead-everywhere tombstones enter deliberately
        # above, so their (now purposeless) durable entry cleans up
        # while the tombstone record survives as audit.
        if fid in superseded_ids:
            skipped.pop(fid, None)
            changes += 1

    promoted_before = len(coerce_sequence(plan["promoted_ids"]))
    prune_promoted_ids(plan, superseded_ids)
    changes += max(0, promoted_before - len(coerce_sequence(plan["promoted_ids"])))

    for cluster in coerce_mapping(plan["clusters"]).values():
        issue_ids = coerce_sequence(cluster.get("issue_ids"))
        kept_issue_ids = [fid for fid in issue_ids if fid not in superseded_ids]
        if len(kept_issue_ids) != len(issue_ids):
            changes += len(issue_ids) - len(kept_issue_ids)
            cluster["issue_ids"] = kept_issue_ids
        for step in coerce_sequence(cluster.get("action_steps")):
            if not isinstance(step, dict):
                continue
            refs = coerce_sequence(step.get("issue_refs"))
            kept_refs = [fid for fid in refs if fid not in superseded_ids]
            if len(kept_refs) != len(refs):
                changes += len(refs) - len(kept_refs)
                step["issue_refs"] = kept_refs

    for fid in superseded_ids:
        override = coerce_mapping(plan["overrides"]).get(fid)
        if override and override.get("cluster"):
            override["cluster"] = None
            changes += 1

    result.changes += changes


def _supersede_dead_references(
    plan: PlanModel,
    state: StateModel,
    *,
    referenced_ids: set[str],
    now: str,
    result: ReconcileResult,
    known_ids: set[str] | None = None,
    has_unreadable_sibling: bool = False,
) -> None:
    for fid in sorted(referenced_ids):
        if issue_exists_in_state(state, fid):
            continue
        if id_kept_from_other_language(
            state,
            fid,
            known_ids=known_ids,
            has_unreadable_sibling=has_unreadable_sibling,
        ):
            continue
        if _supersede_id(plan, state, fid, now):
            result.superseded.append(fid)
            result.changes += 1


def _action_referenced_plan_issue_ids(plan: PlanModel) -> set[str]:
    referenced_ids: set[str] = set()
    referenced_ids.update(coerce_sequence(plan["queue_order"]))
    referenced_ids.update(coerce_sequence(plan["promoted_ids"]))
    for cluster in coerce_mapping(plan["clusters"]).values():
        referenced_ids.update(coerce_sequence(cluster.get("issue_ids")))
    return {
        fid for fid in referenced_ids
        if isinstance(fid, str)
        and fid
        and not any(fid.startswith(prefix) for prefix in SYNTHETIC_PREFIXES)
    }


def _supersede_nonactionable_action_references(
    plan: PlanModel,
    state: StateModel,
    *,
    now: str,
    result: ReconcileResult,
) -> None:
    issues = work_items_of(state) or coerce_mapping(state.get("issues"))
    for fid in sorted(_action_referenced_plan_issue_ids(plan)):
        issue = issues.get(fid)
        if issue is None:
            continue
        if issue.get("status") in _ALIVE_STATUSES:
            continue
        if _has_durable_skip(plan, fid):
            _remove_action_references(plan, fid, now)
            result.changes += 1
            continue
        if _supersede_id(plan, state, fid, now):
            result.superseded.append(fid)
            result.changes += 1


def _complete_empty_manual_clusters(
    plan: PlanModel,
    *,
    pre_sizes: dict[str, int],
    result: ReconcileResult,
) -> None:
    clusters = coerce_mapping(plan["clusters"])
    for name, prev_size in pre_sizes.items():
        if prev_size == 0:
            continue
        cluster = clusters.get(name)
        if cluster is None or len(coerce_sequence(cluster.get("issue_ids"))) != 0:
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
            # ``add_to_cluster`` reactivates done clusters (Q9); here the
            # shared sync owns the reactivation record, so undo the flip
            # and let it fire with its ``cluster_reactivated`` log entry.
            cluster["execution_status"] = EXECUTION_STATUS_DONE
        # Log the re-attachment (Q1): the supersession strip wrote a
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
    ensure_plan_defaults(plan)
    ensure_state_defaults(state)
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
    referenced_ids = _referenced_plan_issue_ids(plan)

    clusters = coerce_mapping(plan["clusters"])
    pre_sizes: dict[str, int] = {
        name: len(coerce_sequence(cluster.get("issue_ids")))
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

    # Resurface BEFORE the cluster sync (Q16): a resurfaced member flips
    # deferred -> open here, so the shared sync below reactivates its
    # done cluster in this same scan instead of the next one.
    scan_count = state.get("scan_count", 0)
    resurfaced = resurface_stale_skips(plan, scan_count)
    if resurfaced:
        result.resurfaced = resurfaced
        result.changes += len(resurfaced)
        issues = work_items_of(state) or coerce_mapping(state.get("issues"))
        for fid in resurfaced:
            issue = issues.get(fid)
            if issue and issue.get("status") == Status.DEFERRED:
                issue["status"] = Status.OPEN

    _complete_empty_manual_clusters(plan, pre_sizes=pre_sizes, result=result)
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
