"""Auto-clustering algorithm — groups issues into task clusters."""

from __future__ import annotations

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.config import DEFAULT_TARGET_STRICT_SCORE
from amussis.engine._plan.operations.cluster.sync import (
    prune_stale_clusters as _prune_stale_clusters,
)
from amussis.engine._plan.operations.cluster.sync import (
    sync_issue_clusters as _sync_issue_clusters,
)
from amussis.engine._plan.operations.cluster.sync import (
    sync_subjective_clusters as _sync_subjective_clusters,
)
from amussis.engine._plan.operations.cluster.semantics import cluster_is_active
from amussis.engine._plan.schema.constants import AUTO_PREFIX, is_synthetic_id
from amussis.engine._plan.policy.subjective import SubjectiveVisibility
from amussis.engine.contracts.plan_types import PlanModel
from amussis.engine._plan.schema import ensure_plan_defaults
from amussis.engine._plan.sync.context import is_mid_cycle
from amussis.engine._plan.triage.protection import (
    clear_protected_triage_artifacts,
    guarded_protected_ids,
    protection_state,
)
from amussis.engine.contracts.issues import utc_now
from amussis.engine.contracts.state_reads import work_items_of
from amussis.engine.contracts.state_types import StateModel


def _clear_missing_cluster_override(
    override: dict,
    clusters: dict,
    now: str,
) -> int:
    cluster_name = override.get("cluster")
    if not cluster_name or cluster_name in clusters:
        return 0
    override["cluster"] = None
    override["updated_at"] = now
    return 1


def _canonical_cluster_membership(
    clusters: dict,
    *,
    protected_issue_ids: set[str],
) -> dict[str, str]:
    canonical: dict[str, str] = {}
    for name, cluster in clusters.items():
        if not isinstance(cluster, dict):
            continue
        for issue_id in coerce_sequence(cluster.get("issue_ids")):
            if issue_id in protected_issue_ids:
                continue
            if issue_id not in canonical or not cluster.get("auto"):
                canonical[issue_id] = name
    return canonical


def _sync_override_to_canonical_cluster(
    issue_id: str,
    cluster_name: str,
    overrides: dict,
    now: str,
) -> int:
    override = overrides.get(issue_id)
    if override is None:
        overrides[issue_id] = {
            "issue_id": issue_id,
            "cluster": cluster_name,
            "created_at": now,
            "updated_at": now,
        }
        return 1
    if override.get("cluster") == cluster_name:
        return 0
    override["cluster"] = cluster_name
    override["updated_at"] = now
    return 1


def _clear_stale_override_cluster_refs(
    overrides: dict,
    clusters: dict,
    canonical: dict[str, str],
    now: str,
) -> int:
    repaired = 0
    for issue_id, override in overrides.items():
        ref = override.get("cluster")
        if not ref or ref not in clusters or issue_id in canonical:
            continue
        override["cluster"] = None
        override["updated_at"] = now
        repaired += 1
    return repaired


def _repair_ghost_cluster_refs(plan: PlanModel, now: str) -> int:
    """Cross-check cluster membership between cluster.issue_ids and overrides.

    Repairs three kinds of drift:
    1. Override points to a cluster that does not exist → clear override.
    2. Override points to cluster X, but issue is not in X's issue_ids → add it.
    3. Issue is in cluster.issue_ids but override points elsewhere (or has no
       cluster ref) → update override to match cluster.issue_ids.

    cluster.issue_ids is treated as authoritative when it disagrees with
    the override, because the sync helpers always write issue_ids first.
    """
    clusters = coerce_mapping(plan["clusters"])
    overrides = coerce_mapping(plan["overrides"])
    repaired = 0

    for override in overrides.values():
        repaired += _clear_missing_cluster_override(override, clusters, now)

    if protection_state(plan).corrupt:
        return repaired

    candidate_ids = {
        issue_id
        for cluster in clusters.values()
        if isinstance(cluster, dict)
        for issue_id in coerce_sequence(cluster.get("issue_ids"))
        if isinstance(issue_id, str) and issue_id
    }
    canonical = _canonical_cluster_membership(
        clusters,
        protected_issue_ids=guarded_protected_ids(plan, candidates=candidate_ids),
    )

    for issue_id, cluster_name in canonical.items():
        repaired += _sync_override_to_canonical_cluster(issue_id, cluster_name, overrides, now)

    repaired += _clear_stale_override_cluster_refs(overrides, clusters, canonical, now)

    return repaired


def _existing_auto_cluster_keys(clusters: dict) -> dict[str, str]:
    existing_by_key: dict[str, str] = {}
    for name, cluster in list(clusters.items()):
        if cluster.get("auto"):
            cluster_key = cluster.get("cluster_key", "")
            if cluster_key:
                existing_by_key[cluster_key] = name
    return existing_by_key


def _sync_auto_clusters(
    plan: PlanModel,
    state: StateModel,
    issues: dict,
    clusters: dict,
    existing_by_key: dict[str, str],
    now: str,
    *,
    target_strict: float,
    policy: SubjectiveVisibility | None,
) -> int:
    active_auto_keys: set[str] = set()
    changes = 0
    changes += _sync_issue_clusters(
        plan, issues, clusters, existing_by_key, active_auto_keys, now,
    )
    changes += _sync_subjective_clusters(
        plan, state, issues, clusters, existing_by_key, active_auto_keys, now,
        target_strict=target_strict,
        policy=policy,
    )
    changes += _prune_stale_clusters(
        plan, issues, clusters, active_auto_keys, now,
    )
    return changes


def _cluster_dicts(plan: PlanModel) -> list[dict]:
    return [
        cluster
        for cluster in coerce_mapping(plan["clusters"]).values()
        if isinstance(cluster, dict)
    ]


def _nonempty_issue_ids(cluster: dict) -> set[str]:
    return {
        issue_id
        for issue_id in coerce_sequence(cluster.get("issue_ids"))
        if isinstance(issue_id, str) and issue_id
    }


def _cluster_candidate_ids(clusters: list[dict]) -> set[str]:
    candidate_ids: set[str] = set()
    for cluster in clusters:
        candidate_ids |= _nonempty_issue_ids(cluster)
    return candidate_ids


def _evictable_cluster_ids(cluster: dict, protected_ids: set[str]) -> set[str]:
    return {
        issue_id
        for issue_id in _nonempty_issue_ids(cluster)
        if issue_id not in protected_ids and not is_synthetic_id(issue_id)
    }


def _cluster_stays_active(cluster: dict) -> bool:
    return bool(
        not cluster.get("auto")
        or cluster.get("user_modified")
        or cluster_is_active(cluster)
    )


def _active_auto_clusters(plan: PlanModel) -> list[dict]:
    return [
        cluster
        for cluster in _cluster_dicts(plan)
        if cluster.get("auto") and cluster_is_active(cluster)
    ]


def _evict_queue_ids(
    plan: PlanModel,
    order: list[str],
    evict_ids: set[str],
) -> tuple[list[str], int]:
    if not evict_ids:
        return order, 0
    before = len(order)
    plan["queue_order"] = [oid for oid in order if oid not in evict_ids]
    filtered = plan["queue_order"]
    return filtered, before - len(filtered)


def _should_enqueue_issue_id(
    issue_id: object,
    existing: set[str],
    skipped: set[str],
    protected_ids: set[str],
) -> bool:
    if not isinstance(issue_id, str) or not issue_id:
        return False
    return (
        issue_id not in skipped
        and issue_id not in existing
        and issue_id not in protected_ids
    )


def _append_cluster_queue_ids(
    cluster: dict,
    order: list[str],
    existing: set[str],
    skipped: set[str],
    protected_ids: set[str],
) -> int:
    added = 0
    for issue_id in coerce_sequence(cluster.get("issue_ids")):
        if not _should_enqueue_issue_id(issue_id, existing, skipped, protected_ids):
            continue
        order.append(issue_id)
        existing.add(issue_id)
        added += 1
    return added


def _evictable_auto_cluster_issue_ids(plan: PlanModel) -> set[str]:
    """Return queue_order IDs that belong to non-active auto-clusters.

    After sync rewrites a cluster (e.g. Rust detectors losing auto_queue),
    the cluster's execution_policy is already updated to planned_only and
    execution_status to review. So we can't rely on the old policy value.
    Instead: collect detector-based IDs from all non-active auto-clusters,
    then subtract IDs owned by any active cluster (handles cross-cluster moves).

    Synthetic IDs (subjective::*, triage::*, workflow::*) are never evicted
    here — their lifecycle is managed by sync_subjective_dimensions.
    """
    clusters = _cluster_dicts(plan)
    candidate_ids = _cluster_candidate_ids(clusters)
    protected_ids = guarded_protected_ids(plan, candidates=candidate_ids)

    active_ids: set[str] = set()
    inactive_ids: set[str] = set()
    for cluster in clusters:
        ids = _evictable_cluster_ids(cluster, protected_ids)
        # A user-modified auto cluster keeps its members queued even when
        # detector policy would demote it to review — the user promoted this
        # work, eviction must not strand it.
        if _cluster_stays_active(cluster):
            active_ids |= ids
        else:
            inactive_ids |= ids
    return inactive_ids - active_ids


def _sync_active_auto_cluster_queue_membership(plan: PlanModel) -> int:
    order: list[str] = coerce_sequence(plan["queue_order"])
    skipped = set(coerce_mapping(plan["skipped"]).keys())
    active_clusters = _active_auto_clusters(plan)
    protected_ids = guarded_protected_ids(
        plan, candidates=_cluster_candidate_ids(active_clusters)
    )
    evict_ids = _evictable_auto_cluster_issue_ids(plan)
    order, changes = _evict_queue_ids(plan, order, evict_ids)
    existing = set(order)
    for cluster in active_clusters:
        changes += _append_cluster_queue_ids(
            cluster, order, existing, skipped, protected_ids
        )
    return changes


def auto_cluster_issues(
    plan: PlanModel,
    state: StateModel,
    *,
    target_strict: float = DEFAULT_TARGET_STRICT_SCORE,
    policy: SubjectiveVisibility | None = None,
) -> int:
    """Regenerate auto-clusters from current open issues.

    Returns count of changes made (clusters created, updated, or deleted).
    """
    ensure_plan_defaults(plan)
    clear_protected_triage_artifacts(plan, state)
    if is_mid_cycle(plan):
        return 0

    issues = (work_items_of(state) or coerce_mapping(state.get("issues")))
    clusters = coerce_mapping(plan["clusters"])

    now = utc_now()
    changes = _sync_auto_clusters(
        plan,
        state,
        issues,
        clusters,
        _existing_auto_cluster_keys(clusters),
        now,
        target_strict=target_strict,
        policy=policy,
    )
    changes += _repair_ghost_cluster_refs(plan, now)
    changes += _sync_active_auto_cluster_queue_membership(plan)

    plan["updated"] = now
    return changes


__all__ = [
    "AUTO_PREFIX",
    "auto_cluster_issues",
]
