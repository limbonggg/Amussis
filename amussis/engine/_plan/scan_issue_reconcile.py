"""Post-scan reconciliation for stale or disappeared issue references."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.engine._plan.annotations import get_issue_note
from amussis.engine._plan.cluster_semantics import (
    EXECUTION_STATUS_ACTIVE,
    EXECUTION_STATUS_DONE,
    cluster_is_active,
    infer_cluster_execution_status,
)
from amussis.engine._plan.constants import SYNTHETIC_PREFIXES
from amussis.engine._plan.operations.cluster import add_to_cluster
from amussis.engine._plan.operations.lifecycle import clear_focus_if_cluster_empty
from amussis.engine._plan.operations.meta import append_log_entry
from amussis.engine._plan.operations.skip import resurface_stale_skips
from amussis.engine._plan.policy.stale import (
    id_kept_from_other_language,
    issue_exists_in_state,
)
from amussis.engine._plan.promoted_ids import prune_promoted_ids
from amussis.engine._plan.schema import (
    EPIC_PREFIX,
    PlanModel,
    SupersededEntry,
    ensure_plan_defaults,
)
from amussis.engine._plan.skip_policy import skip_kind_state_status
from amussis.engine._plan.triage.protection import clear_protected_triage_artifacts
from amussis.engine._state.schema import (
    StateModel,
    ensure_state_defaults,
    utc_now,
    work_items_of,
)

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


_ALIVE_STATUSES = frozenset({"open", "deferred", "triaged_out"})


def _is_issue_alive(state: StateModel, issue_id: str) -> bool:
    """Return True if the issue exists and is actionable (open/deferred/triaged_out)."""
    issue = (work_items_of(state) or coerce_mapping(state.get("issues"))).get(issue_id)
    if issue is None:
        return False
    return issue.get("status") in _ALIVE_STATUSES


def _has_durable_skip(plan: PlanModel, issue_id: str) -> bool:
    entry = coerce_mapping(plan.get("skipped")).get(issue_id, {})
    return skip_kind_state_status(str(entry.get("kind", ""))) in {
        "false_positive", "wontfix",
    }


def _remove_action_references(plan: PlanModel, issue_id: str, now: str) -> None:
    """Detach completed work without discarding its deliberate disposition."""
    order = coerce_sequence(plan.get("queue_order"))
    if issue_id in order:
        order.remove(issue_id)
    prune_promoted_ids(plan, {issue_id})
    for cluster in coerce_mapping(plan.get("clusters")).values():
        ids = coerce_sequence(cluster.get("issue_ids"))
        if issue_id in ids:
            ids.remove(issue_id)
        for step in coerce_sequence(cluster.get("action_steps")):
            if isinstance(step, dict):
                refs = coerce_sequence(step.get("issue_refs"))
                step["issue_refs"] = [fid for fid in refs if fid != issue_id]
    override = coerce_mapping(plan.get("overrides")).get(issue_id)
    if override and override.get("cluster"):
        override["cluster"] = None
        override["updated_at"] = now


def _origin_cluster_of(plan: PlanModel, issue_id: str) -> str | None:
    """Return the manual cluster currently holding ``issue_id``, if any.

    Captured before ``_remove_action_references`` strips membership so a
    later reactivation round trip can re-attach the reappeared issue to its
    original cluster. Only manual clusters qualify: auto clusters own their
    membership and execution status through auto-cluster sync, and epic
    clusters through epic reconciliation.
    """
    clusters = coerce_mapping(plan.get("clusters"))
    for name, cluster in clusters.items():
        if name.startswith(EPIC_PREFIX) or cluster.get("auto"):
            continue
        if issue_id in coerce_sequence(cluster.get("issue_ids")):
            return name
    override = coerce_mapping(plan.get("overrides")).get(issue_id)
    if isinstance(override, dict):
        origin = override.get("cluster")
        if not isinstance(origin, str) or not origin:
            return None
        cluster = clusters.get(origin)
        if cluster is None or origin.startswith(EPIC_PREFIX) or cluster.get("auto"):
            return None
        return origin
    return None


def _supersede_id(
    plan: PlanModel,
    state: StateModel,
    issue_id: str,
    now: str,
) -> bool:
    """Move a disappeared issue to superseded. Returns True if changed."""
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
    coerce_mapping(plan.get("skipped")).pop(issue_id, None)

    return True


def _prune_old_superseded(plan: PlanModel, now_dt: datetime) -> list[str]:
    """Remove superseded entries older than TTL. Returns pruned IDs."""
    superseded = coerce_mapping(plan.get("superseded"))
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
        coerce_mapping(plan.get("overrides")).pop(fid, None)

    return to_prune


def _referenced_plan_issue_ids(plan: PlanModel) -> set[str]:
    referenced_ids: set[str] = set()
    referenced_ids.update(coerce_sequence(plan.get("queue_order")))
    referenced_ids.update(coerce_mapping(plan.get("skipped")).keys())
    referenced_ids.update(coerce_mapping(plan.get("overrides")).keys())
    for cluster in coerce_mapping(plan.get("clusters")).values():
        referenced_ids.update(coerce_sequence(cluster.get("issue_ids")))
    already_superseded = set(coerce_mapping(plan.get("superseded")).keys())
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
    superseded = coerce_mapping(plan.get("superseded"))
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
        fid for fid in coerce_mapping(plan.get("superseded"))
        if isinstance(fid, str) and fid
    }
    if not superseded_ids:
        return

    changes = 0
    order = coerce_sequence(plan.get("queue_order"))
    kept_order = [fid for fid in order if fid not in superseded_ids]
    if len(kept_order) != len(order):
        changes += len(order) - len(kept_order)
        order[:] = kept_order

    skipped = coerce_mapping(plan.get("skipped"))
    for fid in list(skipped):
        if fid in superseded_ids:
            skipped.pop(fid, None)
            changes += 1

    promoted_before = len(coerce_sequence(plan.get("promoted_ids")))
    prune_promoted_ids(plan, superseded_ids)
    changes += max(0, promoted_before - len(coerce_sequence(plan.get("promoted_ids"))))

    for cluster in coerce_mapping(plan.get("clusters")).values():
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
        override = coerce_mapping(plan.get("overrides")).get(fid)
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
    referenced_ids.update(coerce_sequence(plan.get("queue_order")))
    referenced_ids.update(coerce_sequence(plan.get("promoted_ids")))
    for cluster in coerce_mapping(plan.get("clusters")).values():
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
    clusters = coerce_mapping(plan.get("clusters"))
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


_RESOLVED_STATUSES = frozenset({"fixed", "auto_resolved", "wontfix"})


def _reconcile_active_clusters_by_item_status(
    plan: PlanModel,
    state: StateModel,
    *,
    result: ReconcileResult,
) -> None:
    """Mark active clusters as done when all their items are resolved."""
    clusters = coerce_mapping(plan.get("clusters"))
    issues = work_items_of(state) or coerce_mapping(state.get("issues"))
    for name, cluster in clusters.items():
        if not cluster_is_active(cluster):
            continue
        issue_ids = coerce_sequence(cluster.get("issue_ids"))
        if not issue_ids:
            continue
        all_resolved = all(
            issues.get(fid, {}).get("status") in _RESOLVED_STATUSES
            for fid in issue_ids
        )
        if not all_resolved:
            continue
        cluster["execution_status"] = EXECUTION_STATUS_DONE
        result.clusters_completed.append(name)
        append_log_entry(
            plan,
            "cluster_done",
            issue_ids=issue_ids,
            cluster_name=name,
            actor="system",
            detail={"reason": "all items resolved in state"},
        )
        result.changes += 1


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
    superseded = coerce_mapping(plan.get("superseded"))
    if not superseded:
        return
    clusters = coerce_mapping(plan.get("clusters"))
    issues = (work_items_of(state) or coerce_mapping(state.get("issues")))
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
        add_to_cluster(plan, origin, [fid])


def _reactivate_done_clusters_with_actionable_members(
    plan: PlanModel,
    state: StateModel,
    *,
    result: ReconcileResult,
) -> None:
    """Reopen DONE manual clusters only for genuinely open members.

    A scan can report a member as open again after auto-resolution, but a
    deferred or triaged-out member is deliberately parked and must not
    override the cluster's completion authority. Durable skips remain inert
    even if an inconsistent state still reports them as open. Auto-cluster
    execution status is owned by auto-cluster sync and left untouched.
    """
    clusters = coerce_mapping(plan.get("clusters"))
    issues = (work_items_of(state) or coerce_mapping(state.get("issues")))
    for name, cluster in clusters.items():
        if name.startswith(EPIC_PREFIX) or cluster.get("auto"):
            continue
        if infer_cluster_execution_status(cluster) != EXECUTION_STATUS_DONE:
            continue
        actionable = [
            fid
            for fid in coerce_sequence(cluster.get("issue_ids"))
            if issues.get(fid, {}).get("status") == "open"
            and not _has_durable_skip(plan, fid)
        ]
        if not actionable:
            continue
        cluster["execution_status"] = EXECUTION_STATUS_ACTIVE
        result.clusters_reactivated.append(name)
        result.changes += 1
        append_log_entry(
            plan,
            "cluster_reactivated",
            issue_ids=actionable,
            cluster_name=name,
            actor="system",
            detail={"reason": "cluster members actionable again"},
        )


def _reconcile_epic_clusters(
    plan: PlanModel,
    state: StateModel,
    *,
    result: ReconcileResult,
    known_ids: set[str] | None = None,
    has_unreadable_sibling: bool = False,
) -> None:
    clusters = coerce_mapping(plan.get("clusters"))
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
    superseded = coerce_mapping(plan.get("superseded"))
    return frozenset(
        issue_id
        for issue_id, entry in coerce_mapping(plan.get("skipped")).items()
        if issue_id not in superseded
        and isinstance(entry, dict)
        and entry.get("kind") == "false_positive"
    )


def _sync_skipped_issue_statuses(plan: PlanModel, state: StateModel) -> None:
    """Sync state status for skipped issues that are still 'open'.

    Ensures state is authoritative: temporary → deferred, triaged_out → triaged_out.
    Runs on every reconcile so existing data gets migrated on next scan.
    """
    skipped = coerce_mapping(plan.get("skipped"))
    issues = (work_items_of(state) or coerce_mapping(state.get("issues")))
    for fid, entry in skipped.items():
        issue = issues.get(fid)
        if issue is None or issue.get("status") != "open":
            continue
        kind = str(entry.get("kind", ""))
        target_status = skip_kind_state_status(kind)
        if target_status and target_status != "open":
            issue["status"] = target_status


def _purge_semantic_correction_uncommitted(
    plan: PlanModel,
    state: StateModel,
    *,
    result: ReconcileResult,
) -> None:
    """Drop system-invalidated findings from the pending commit ledger."""

    issues = work_items_of(state) or coerce_mapping(state.get("issues"))
    uncommitted = coerce_sequence(plan.get("uncommitted_issues"))
    retained: list[str] = []
    removed = 0
    for issue_id in uncommitted:
        issue = issues.get(issue_id)
        attestation = coerce_mapping(issue.get("resolution_attestation")) if issue else {}
        if (
            issue
            and issue.get("status") == "false_positive"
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

    clusters = coerce_mapping(plan.get("clusters"))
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
    _complete_empty_manual_clusters(plan, pre_sizes=pre_sizes, result=result)
    _reconcile_active_clusters_by_item_status(plan, state, result=result)
    _reconcile_epic_clusters(
        plan,
        state,
        result=result,
        known_ids=known_ids,
        has_unreadable_sibling=has_unreadable_sibling,
    )
    _reactivate_done_clusters_with_actionable_members(plan, state, result=result)

    clear_focus_if_cluster_empty(plan)

    scan_count = state.get("scan_count", 0)

    resurfaced = resurface_stale_skips(plan, scan_count)
    if resurfaced:
        result.resurfaced = resurfaced
        result.changes += len(resurfaced)
        issues = (work_items_of(state) or coerce_mapping(state.get("issues")))
        for fid in resurfaced:
            issue = issues.get(fid)
            if issue and issue.get("status") == "deferred":
                issue["status"] = "open"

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
