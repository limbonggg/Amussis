"""Supersession core: dead/non-actionable reference retirement + TTL prune."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.engine.contracts.plan_annotations import get_issue_note
from amussis.engine._plan.schema.constants import SYNTHETIC_PREFIXES
from amussis.engine._plan.operations.promoted_ids import prune_promoted_ids
from amussis.engine._plan.policy.stale import id_kept_from_other_language, issue_exists_in_state
from amussis.engine.contracts.plan_types import PlanModel, SupersededEntry
from amussis.engine.contracts.state_reads import work_items_of
from amussis.engine.contracts.state_types import StateModel
from amussis.engine._plan.sync.reconcile_core_helpers import (
    _ALIVE_STATUSES,
    _has_durable_skip as _has_durable_skip_impl,
    clear_override_cluster,
    collect_superseded_strip_ids,
    drop_revived_durable_tombstones,
    manual_cluster_holding,
    nonactionable_reference_action,
    override_origin_cluster,
    remove_issue_from_cluster,
    restore_cluster_membership,
    strip_superseded_action_references,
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



def _is_issue_alive(state: StateModel, issue_id: str) -> bool:
    """Return True if the issue exists and is actionable (open/deferred/triaged_out)."""
    issue = (work_items_of(state) or coerce_mapping(state.get("issues"))).get(issue_id)
    if issue is None:
        return False
    return issue.get("status") in _ALIVE_STATUSES


def _has_durable_skip(plan: PlanModel, issue_id: str) -> bool:
    return _has_durable_skip_impl(plan, issue_id)


def _remove_action_references(
    plan: PlanModel, issue_id: str, now: str, *, reason: str = "scan supersession"
) -> None:
    """Detach completed work without discarding its deliberate disposition.

    Every cluster membership stripped here gets a matching system
    ``cluster_remove`` execution-log entry: load-time log replay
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
        remove_issue_from_cluster(plan, name, cluster, issue_id, reason=reason)
    clear_override_cluster(plan, issue_id, now)


def _origin_cluster_of(plan: PlanModel, issue_id: str) -> str | None:
    """Return the manual cluster currently holding ``issue_id``, if any.

    Captured before ``_remove_action_references`` strips membership so a
    later reactivation round trip can re-attach the reappeared issue to its
    original cluster. Only manual clusters qualify: auto clusters own their
    membership and execution status through auto-cluster sync. Epic
    clusters DO qualify for the origin record: their membership is
    rebuilt by epic reconciliation from alive issues, but the origin
    capture is the audit trail that lets a reappeared member's placement
    be recovered. Restoration still refuses epic targets (see
    ``_restore_reappeared_superseded_ids``).
    """
    clusters = coerce_mapping(plan["clusters"])
    direct = manual_cluster_holding(clusters, issue_id)
    if direct is not None:
        return direct
    override = coerce_mapping(plan["overrides"]).get(issue_id)
    return override_origin_cluster(clusters, override)


def _supersede_id(
    plan: PlanModel,
    state: StateModel,
    issue_id: str,
    now: str,
) -> bool:
    """Move a disappeared issue to superseded. Returns True if changed.

    A durable skip (permanent / false_positive) is inert: it is a
    deliberate user completion act, and supersession must never pop it
    or write a superseded record over it. Callers that already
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
    # Dead-everywhere tombstones: an id absent from this state and not
    # owned by any sibling drops its skip bookkeeping with the tombstone
    # (the deliberate disposition has nothing left to protect), while
    # the tombstone record itself is kept as audit. Durable skips for
    # ids alive or possibly alive elsewhere stay inert. Resurface
    # compounding: an id that is actionable again in state will be
    # restored below — its skip bookkeeping must survive this prune so
    # ``resurface`` can own the expiry decision in the same scan.
    result.changes += drop_revived_durable_tombstones(
        plan,
        state,
        known_ids=known_ids,
        has_unreadable_sibling=has_unreadable_sibling,
    )
    superseded_ids = collect_superseded_strip_ids(
        plan,
        state,
        known_ids=known_ids,
        has_unreadable_sibling=has_unreadable_sibling,
    )
    if not superseded_ids:
        return
    result.changes += strip_superseded_action_references(plan, superseded_ids)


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
        # Suppressed alive findings stay open but can never be worked: detach
        # action references without tombstoning (suppression is reversible).
        # Closed suppressed references keep their audit trail and fall through
        # to the durable-skip/tombstone paths below.
        action, reason = nonactionable_reference_action(plan, fid, issue)
        if action == "keep":
            continue
        if action == "remove":
            _remove_action_references(plan, fid, now, reason=reason)
            result.changes += 1
            continue
        if _supersede_id(plan, state, fid, now):
            result.superseded.append(fid)
            result.changes += 1


def _restore_sibling_kept_memberships(
    plan: PlanModel,
    state: StateModel,
    *,
    snapshot: dict[str, list[str]],
    known_ids: set[str] | None,
    has_unreadable_sibling: bool,
    result: ReconcileResult,
) -> None:
    """Re-attach sibling-kept members normalization stripped as superseded.

    Load normalization excludes every superseded id from cluster
    membership before the prune guard can judge it, so a sibling-owned
    (or possibly sibling-owned) pre-tombstoned member vanishes before
    ``pre_members`` is taken. Restore those snapshot memberships here,
    clear the stale tombstone, and log ``cluster_add`` (mirroring
    ``_restore_reappeared_superseded_ids`` in ``reconcile.py``) so the
    next load's log replay does not strip the member again.
    """
    if known_ids is None and not has_unreadable_sibling:
        return
    clusters = coerce_mapping(plan["clusters"])
    superseded = coerce_mapping(plan["superseded"])
    for name, members in snapshot.items():
        cluster = clusters.get(name)
        if not isinstance(cluster, dict):
            continue
        # Auto (incl. epic) membership is automation-owned: protection
        # strips protected ids there every pass, so restoring would
        # fight it forever (mirrors _restore_reappeared's auto skip).
        result.changes += restore_cluster_membership(
            plan,
            state,
            name=name,
            cluster=cluster,
            members=members,
            superseded=superseded,
            known_ids=known_ids,
            has_unreadable_sibling=has_unreadable_sibling,
        )


__all__ = [
    "SUPERSEDED_TTL_DAYS",
    "ReconcileResult",
    "_ALIVE_STATUSES",
    "_action_referenced_plan_issue_ids",
    "_find_candidates",
    "_has_durable_skip",
    "_is_issue_alive",
    "_origin_cluster_of",
    "_prune_existing_superseded_references",
    "_prune_old_superseded",
    "_referenced_plan_issue_ids",
    "_remove_action_references",
    "_restore_sibling_kept_memberships",
    "_supersede_dead_references",
    "_supersede_id",
    "_supersede_nonactionable_action_references",
]
