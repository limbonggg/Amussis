"""Canonical cluster mutations for plan operations."""

from __future__ import annotations

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.enums import Status, resolved_statuses
from amussis.engine._plan.operations.cluster.membership import cluster_issue_ids
from amussis.engine._plan.operations.cluster.semantics import (
    ACTION_TYPE_MANUAL_FIX,
    EXECUTION_POLICY_PLANNED_ONLY,
    EXECUTION_STATUS_ACTIVE,
    EXECUTION_STATUS_DONE,
    cluster_is_active,
    infer_cluster_execution_status,
)
from amussis.engine._plan.operations.lifecycle import clear_focus_if_cluster_empty
from amussis.engine._plan.operations.meta import append_log_entry
from amussis.engine._plan.operations.queue import move_items
from amussis.engine.contracts.plan_types import (
    EPIC_PREFIX,
    Cluster,
    PlanModel,
)
from amussis.engine._plan.schema import ensure_plan_defaults
from amussis.engine._plan.schema.skip_policy import skip_kind_state_status
from amussis.engine._plan.triage.protection import guarded_protected_ids
from amussis.engine.contracts.state_reads import work_items_of
from amussis.engine.contracts.state_types import StateModel
from amussis.engine.contracts.issues import utc_now


def _cluster_or_raise(plan: PlanModel, cluster_name: str) -> Cluster:
    cluster = plan["clusters"].get(cluster_name)
    if cluster is None:
        raise ValueError(f"Cluster {cluster_name!r} does not exist")
    return cluster


def _upsert_cluster_override(
    plan: PlanModel,
    issue_id: str,
    *,
    cluster_name: str,
    timestamp: str,
) -> None:
    if issue_id in guarded_protected_ids(plan, candidates=[issue_id]):
        return
    overrides = plan["overrides"]
    if issue_id not in overrides:
        overrides[issue_id] = {"issue_id": issue_id, "created_at": timestamp}
    overrides[issue_id]["cluster"] = cluster_name
    overrides[issue_id]["updated_at"] = timestamp


def _clear_cluster_override(
    plan: PlanModel,
    issue_id: str,
    *,
    cluster_name: str,
    timestamp: str,
) -> None:
    override = plan["overrides"].get(issue_id)
    if override and override.get("cluster") == cluster_name:
        override["cluster"] = None
        override["updated_at"] = timestamp


def _copy_missing_cluster_metadata(target: Cluster, source: Cluster) -> None:
    if not target.get("description") and source.get("description"):
        target["description"] = source["description"]
    if not target.get("action_steps") and source.get("action_steps"):
        target["action_steps"] = list(source["action_steps"])
    if not target.get("action") and source.get("action"):
        target["action"] = source["action"]


def create_cluster(
    plan: PlanModel,
    name: str,
    description: str | None = None,
    action: str | None = None,
) -> Cluster:
    """Create a named cluster. Raises ValueError for invalid or duplicate names."""
    if not name.strip() or any(not ch.isprintable() for ch in name):
        raise ValueError(
            "Cluster names must be non-empty and contain only printable characters"
        )
    ensure_plan_defaults(plan)
    if name.startswith("auto/"):
        raise ValueError(
            f"Cluster names starting with 'auto/' are reserved for auto-clusters: {name!r}"
        )
    if name.startswith("epic/"):
        raise ValueError(
            f"Cluster names starting with 'epic/' are reserved for triage epics: {name!r}"
        )
    if name in plan["clusters"]:
        raise ValueError(f"Cluster {name!r} already exists")
    now = utc_now()
    cluster: Cluster = {
        "name": name,
        "description": description,
        "issue_ids": [],
        "created_at": now,
        "updated_at": now,
        "auto": False,
        "cluster_key": "",
        "action": action,
        "action_type": ACTION_TYPE_MANUAL_FIX,
        "execution_policy": EXECUTION_POLICY_PLANNED_ONLY,
        "execution_status": EXECUTION_STATUS_ACTIVE,
        "user_modified": False,
    }
    plan["clusters"][name] = cluster
    return cluster


def _reactivate_done_cluster(cluster: Cluster) -> None:
    """A done cluster receiving new members stops being done."""
    if infer_cluster_execution_status(cluster) == EXECUTION_STATUS_DONE:  # type: ignore[arg-type]
        cluster["execution_status"] = EXECUTION_STATUS_ACTIVE


def add_to_cluster(
    plan: PlanModel,
    cluster_name: str,
    issue_ids: list[str],
) -> int:
    """Add issue IDs to a cluster. Returns count added.

    For non-auto clusters, also ensures the issue IDs appear in
    ``queue_order`` so they're visible in ``amussis next`` — unless the
    issue is skipped: membership is retained for skipped issues
    (skip deliberately keeps ownership), but queue placement would
    violate the queue∩skipped invariant and ``save_plan`` refuses it.
    Adding genuinely new members to a ``done`` cluster reactivates it
    instead of burying queued work under a completed cluster.

    Exception: manual-cluster membership re-verifies a pending
    ``triage_observe_auto`` skip as genuine work, so that pending entry
    is popped and the issue queues instead of lingering OPEN, skipped,
    and unqueued behind its own cluster membership. Durable user skips
    (permanent / false_positive) are never popped here.
    """
    ensure_plan_defaults(plan)
    cluster = _cluster_or_raise(plan, cluster_name)
    member_ids: list[str] = cluster["issue_ids"]
    member_set = set(member_ids)
    queue_order: list[str] = coerce_sequence(plan["queue_order"])
    queue_set = set(queue_order)
    is_manual = not cluster.get("auto")
    protected_ids = guarded_protected_ids(plan, candidates=issue_ids)
    skipped_map = coerce_mapping(plan["skipped"])
    skipped_ids = set(skipped_map)
    count = 0
    now = utc_now()
    for fid in issue_ids:
        if fid not in member_set:
            member_ids.append(fid)
            member_set.add(fid)
            count += 1
        if is_manual and fid not in protected_ids:
            pending = skipped_map.get(fid)
            if isinstance(pending, dict) and pending.get("kind") == "triage_observe_auto":
                skipped_map.pop(fid, None)
                skipped_ids.discard(fid)
        if (
            is_manual
            and fid not in protected_ids
            and fid not in skipped_ids
            and fid not in queue_set
        ):
            queue_order.append(fid)
            queue_set.add(fid)
        _upsert_cluster_override(
            plan,
            fid,
            cluster_name=cluster_name,
            timestamp=now,
        )

    if count > 0:
        _reactivate_done_cluster(cluster)
        if cluster.get("auto"):
            cluster["user_modified"] = True
    cluster["updated_at"] = now
    return count


def remove_from_cluster(
    plan: PlanModel,
    cluster_name: str,
    issue_ids: list[str],
) -> int:
    """Remove issue IDs from a cluster. Returns count removed."""
    ensure_plan_defaults(plan)
    cluster = _cluster_or_raise(plan, cluster_name)
    member_ids: list[str] = cluster["issue_ids"]
    removed_ids = set(issue_ids)
    remove_counts: dict[str, int] = {}
    for fid in issue_ids:
        remove_counts[fid] = remove_counts.get(fid, 0) + 1
    now = utc_now()
    count = 0
    if remove_counts:
        kept_members: list[str] = []
        for fid in member_ids:
            remaining = remove_counts.get(fid, 0)
            if remaining > 0:
                remove_counts[fid] = remaining - 1
                count += 1
            else:
                kept_members.append(fid)
        if count:
            member_ids[:] = kept_members
    for fid in issue_ids:
        _clear_cluster_override(
            plan,
            fid,
            cluster_name=cluster_name,
            timestamp=now,
        )

    steps: object = cluster.get("action_steps")
    if isinstance(steps, list):
        for step in steps:
            if not isinstance(step, dict):
                continue
            refs = step.get("issue_refs")
            if not isinstance(refs, list):
                continue
            filtered_refs = [
                ref for ref in refs
                if isinstance(ref, str) and ref not in removed_ids
            ]
            if filtered_refs != refs:
                step["issue_refs"] = filtered_refs

    if count > 0 and cluster.get("auto"):
        cluster["user_modified"] = True

    cluster["updated_at"] = now
    clear_focus_if_cluster_empty(plan)
    return count


def delete_cluster(plan: PlanModel, name: str) -> list[str]:
    """Delete a cluster and clear cluster refs from overrides. Returns orphaned IDs."""
    ensure_plan_defaults(plan)
    cluster = _cluster_or_raise(plan, name)
    plan["clusters"].pop(name, None)

    orphaned = list(coerce_sequence(cluster.get("issue_ids")))
    now = utc_now()
    for fid in orphaned:
        _clear_cluster_override(
            plan,
            fid,
            cluster_name=name,
            timestamp=now,
        )

    if plan["active_cluster"] == name:
        plan["active_cluster"] = None

    return orphaned


def merge_clusters(
    plan: PlanModel,
    source_name: str,
    target_name: str,
) -> tuple[int, list[str]]:
    """Move all source issues to target, copy missing metadata, delete source."""
    ensure_plan_defaults(plan)
    if source_name == target_name:
        raise ValueError("Cannot merge a cluster into itself")
    source = _cluster_or_raise(plan, source_name)
    target = _cluster_or_raise(plan, target_name)

    source_ids = list(coerce_sequence(source.get("issue_ids")))
    target_ids: list[str] = target["issue_ids"]
    now = utc_now()

    existing = set(target_ids)
    added = 0
    for fid in source_ids:
        if fid not in existing:
            target_ids.append(fid)
            existing.add(fid)
            added += 1
        _upsert_cluster_override(
            plan,
            fid,
            cluster_name=target_name,
            timestamp=now,
        )

    if added > 0:
        _reactivate_done_cluster(target)
        if target.get("auto") or source.get("auto"):
            target["user_modified"] = True

    _copy_missing_cluster_metadata(target, source)

    target["updated_at"] = now

    plan["clusters"].pop(source_name, None)
    if plan["active_cluster"] == source_name:
        plan["active_cluster"] = None

    return added, source_ids


def move_cluster(
    plan: PlanModel,
    cluster_name: str,
    position: str,
    target: str | None = None,
    offset: int | None = None,
) -> int:
    """Move all cluster members as a contiguous block. Returns count moved.

    Reordering an auto cluster by hand is a user edit: it marks
    the cluster ``user_modified`` so auto sync preserves the placement
    judgment instead of treating the cluster as machine-owned.
    """
    ensure_plan_defaults(plan)
    cluster = _cluster_or_raise(plan, cluster_name)
    member_ids = list(coerce_sequence(cluster.get("issue_ids")))
    if not member_ids:
        return 0

    moved = move_items(plan, member_ids, position, target, offset)
    if moved > 0 and cluster.get("auto"):
        cluster["user_modified"] = True
    return moved


def clusters_holding(plan: PlanModel, issue_ids: list[str]) -> set[str]:
    """Return names of clusters whose membership includes any of ``issue_ids``.

    Tolerates partial plan dicts (direct-helper tests): a missing
    ``clusters`` mapping simply holds nothing.
    """
    targets = set(issue_ids)
    return {
        name
        for name, cluster in coerce_mapping(plan.get("clusters")).items()
        if targets & set(cluster_issue_ids(coerce_mapping(cluster)))
    }


_DURABLE_SKIP_STATUSES = frozenset({Status.FALSE_POSITIVE, Status.WONTFIX})


def _has_durable_skip(plan: PlanModel, issue_id: str) -> bool:
    entry = coerce_mapping(plan["skipped"]).get(issue_id, {})
    return skip_kind_state_status(str(entry.get("kind", ""))) in _DURABLE_SKIP_STATUSES


def sync_manual_cluster_statuses(
    plan: PlanModel,
    state: StateModel,
    *,
    actor: str = "system",
    include_epic: bool = False,
    only_names: set[str] | None = None,
) -> tuple[list[str], list[str]]:
    """Sync manual-cluster execution status with member state statuses.

    The one canonical completion rule, shared by the scan-boundary
    reconcile and every disposition write door (resolve, skip, unskip,
    reopen, backlog):

    - An *active* manual cluster whose members are all resolved
      (``resolved_statuses()``: fixed / auto_resolved / wontfix /
      false_positive) or durably skipped (permanent / false_positive
      skip kinds, which are inert even when state disagrees) transitions
      to ``done``, logs ``cluster_done``, and clears the active-cluster
      focus when it pointed at the cluster.
    - A *done* manual cluster with a genuinely open, non-durably-skipped
      member transitions back to ``active`` and logs
      ``cluster_reactivated`` — the symmetric half of the same rule, so
      reopen/unskip restore focus at the write, not at the next scan.
    - A member absent from state blocks completion and never reactivates
      (absence is not resolution evidence; the scan reconcile owns
      supersession of disappeared ids).

    Auto clusters own their execution status through auto-cluster sync
    and are left untouched on both halves. Epic clusters are excluded by
    default (membership and status are owned by epic reconciliation);
    the resolve living-plan passes ``include_epic=True`` to preserve its
    long-pinned epic completion on the completion half only — epic
    reactivation stays with epic reconciliation everywhere. Pure plan
    mutation: callers own the locks and the save
    (``mutate_state_and_plan`` / the plan lock) — never call a write
    door from inside a transaction that runs this.

    ``only_names`` scopes the sweep to the named clusters (the resolve
    living-plan passes the clusters affected by the current resolve, so
    an unrelated historical cluster sharing a member is never completed
    as a side effect). Default ``None`` sweeps every cluster.

    Returns ``(completed_names, reactivated_names)`` in plan order.
    """
    ensure_plan_defaults(plan)
    clusters = coerce_mapping(plan["clusters"])
    issues = work_items_of(state) or coerce_mapping(state.get("issues"))
    resolved = resolved_statuses()
    completed: list[str] = []
    reactivated: list[str] = []
    for name, cluster in clusters.items():
        if only_names is not None and name not in only_names:
            continue
        is_epic = name.startswith(EPIC_PREFIX)
        if cluster.get("auto") or (is_epic and not include_epic):
            continue
        issue_ids = coerce_sequence(cluster.get("issue_ids"))
        if not issue_ids:
            continue
        issue_list = [fid for fid in issue_ids if isinstance(fid, str)]
        if len(issue_list) != len(issue_ids):
            # Malformed membership (non-string ids): never complete or
            # reactivate on partial evidence — all([]) would be vacuous.
            continue
        if cluster_is_active(cluster):
            all_resolved = all(
                fid in issues
                and (
                    coerce_mapping(issues.get(fid)).get("status") in resolved
                    or _has_durable_skip(plan, fid)
                )
                for fid in issue_list
            )
            if not all_resolved:
                continue
            cluster["execution_status"] = EXECUTION_STATUS_DONE
            completed.append(name)
            append_log_entry(
                plan,
                "cluster_done",
                issue_ids=issue_ids,
                cluster_name=name,
                actor=actor,
                detail={"reason": "all items resolved in state"},
            )
            if plan.get("active_cluster") == name:
                plan["active_cluster"] = None
        elif (
            not is_epic
            and infer_cluster_execution_status(cluster) == EXECUTION_STATUS_DONE
        ):
            actionable = [
                fid
                for fid in issue_list
                if coerce_mapping(issues.get(fid)).get("status") == Status.OPEN
                and not _has_durable_skip(plan, fid)
            ]
            if not actionable:
                continue
            cluster["execution_status"] = EXECUTION_STATUS_ACTIVE
            reactivated.append(name)
            append_log_entry(
                plan,
                "cluster_reactivated",
                issue_ids=actionable,
                cluster_name=name,
                actor=actor,
                detail={"reason": "cluster members actionable again"},
            )
    return completed, reactivated


__all__ = [
    "add_to_cluster",
    "clusters_holding",
    "create_cluster",
    "delete_cluster",
    "merge_clusters",
    "move_cluster",
    "remove_from_cluster",
    "sync_manual_cluster_statuses",
]
