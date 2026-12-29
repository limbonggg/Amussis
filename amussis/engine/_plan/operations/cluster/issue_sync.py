"""Issue auto-cluster synchronization helpers."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from amussis.base.enums import Status
from amussis.engine.contracts.plan_types import PlanModel
from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.registry import DETECTORS, DetectorMeta
from amussis.engine._plan.operations.cluster.semantics import (
    EXECUTION_POLICY_EPHEMERAL_AUTOPROMOTE,
    EXECUTION_STATUS_ACTIVE,
    EXECUTION_STATUS_REVIEW,
    infer_cluster_execution_policy,
    normalize_cluster_semantics,
)
from amussis.engine._plan.operations.cluster.strategy import (
    cluster_name_from_key as _cluster_name_from_key,
)
from amussis.engine._plan.operations.cluster.strategy import (
    generate_action as _generate_action,
)
from amussis.engine._plan.operations.cluster.strategy import (
    generate_description as _generate_description,
)
from amussis.engine._plan.operations.cluster.strategy import (
    grouping_key as _grouping_key,
)
from amussis.engine._plan.triage.protection import guarded_protected_ids

_MIN_CLUSTER_SIZE = 2


def _auto_cluster_execution_status(
    cluster: dict,
    *,
    detector: str = "",
) -> str:
    if (
        infer_cluster_execution_policy(cluster, detector=detector)
        == EXECUTION_POLICY_EPHEMERAL_AUTOPROMOTE
    ):
        return EXECUTION_STATUS_ACTIVE
    return EXECUTION_STATUS_REVIEW


@dataclass(frozen=True)
class AutoClusterSyncResult:
    """Explicit result describing what `_sync_auto_cluster` changed."""

    cluster_name: str
    changed: bool
    created: bool
    member_count: int


def _manual_member_ids(clusters: dict) -> set[str]:
    """Collect all issue IDs belonging to manual (non-auto) clusters."""
    ids: set[str] = set()
    for cluster in clusters.values():
        if not isinstance(cluster, dict):
            continue
        if not cluster.get("auto"):
            ids.update(coerce_sequence(cluster.get("issue_ids")))
    return ids


def _group_clusterable_issues(
    issues: dict,
    *,
    manual_member_ids: set[str],
    protected_issue_ids: set[str] | None = None,
) -> tuple[dict[str, list[str]], dict[str, dict]]:
    """Group open, non-suppressed, non-manual issues by detector/subtype key."""
    protected_ids = protected_issue_ids or set()
    groups: dict[str, list[str]] = defaultdict(list)
    issue_data: dict[str, dict] = {}
    for fid, issue in issues.items():
        if issue.get("status") != Status.OPEN:
            continue
        if issue.get("suppressed"):
            continue
        if fid in manual_member_ids:
            continue
        if fid in protected_ids:
            continue

        detector = issue.get("detector", "")
        meta = DETECTORS.get(detector)
        key = _grouping_key(issue, meta)
        if key is None:
            continue

        groups[key].append(fid)
        issue_data[fid] = issue

    groups = {k: v for k, v in groups.items() if len(v) >= _MIN_CLUSTER_SIZE}
    return groups, issue_data


def _split_cluster_members(
    cluster: dict, member_ids: list[str]
) -> tuple[bool, list[str]]:
    existing_ids = coerce_sequence(cluster.get("issue_ids"))
    member_set = set(member_ids)
    existing_id_set = set(existing_ids)
    new_ids = [fid for fid in member_ids if fid not in existing_id_set]
    departed = [fid for fid in existing_ids if fid not in member_set]
    return bool(new_ids or departed), departed


def _release_departed_overrides(
    overrides: dict, departed: list[str], existing_name: str, now: str
) -> None:
    for fid in departed:
        override = overrides.get(fid)
        if isinstance(override, dict) and override.get("cluster") == existing_name:
            override["cluster"] = None
            override["updated_at"] = now


def _set_member_cluster_overrides(
    overrides: dict, member_ids: list[str], cluster_name: str, now: str
) -> None:
    for fid in member_ids:
        if fid not in overrides:
            overrides[fid] = {"issue_id": fid, "created_at": now}
        overrides[fid]["cluster"] = cluster_name
        overrides[fid]["updated_at"] = now


def _promote_user_cluster_status(cluster: dict, now: str) -> bool:
    if cluster.get("execution_status") != EXECUTION_STATUS_ACTIVE:
        cluster["execution_status"] = EXECUTION_STATUS_ACTIVE
    if normalize_cluster_semantics(cluster):
        cluster["updated_at"] = now
        return True
    return False


def _sync_user_modified_cluster_members(
    plan: PlanModel,
    *,
    clusters: dict,
    existing_name: str,
    member_ids: list[str],
    now: str,
) -> int:
    """Sync member IDs for a user-modified cluster, returns count of changes.

    Membership is reconciled both ways: newly grouped ids join,
    and ids the detector no longer groups here leave — a user-modified
    cluster must not accumulate resolved/departed phantom members.
    User edits to description/action/steps are preserved (only
    membership and overrides sync). The cluster keeps its
    user-promoted execution status: an ``active`` user-modified cluster
    is never demoted to ``review`` by detector policy here.
    """
    cluster = clusters[existing_name]
    changed, departed = _split_cluster_members(cluster, member_ids)
    changes = 0
    # Preserve any remaining user-added members that are still grouped
    # elsewhere? No: ``member_ids`` is the authoritative detector grouping
    # for this key; departed ids simply leave this cluster.
    cluster["issue_ids"] = list(member_ids)
    if changed:
        cluster["updated_at"] = now
        changes = 1
    overrides = coerce_mapping(plan["overrides"])
    _release_departed_overrides(overrides, departed, existing_name, now)
    _set_member_cluster_overrides(overrides, member_ids, existing_name, now)
    # Preserve a user-promoted active status against detector policy.
    if _promote_user_cluster_status(cluster, now):
        changes = 1
    return changes


def _auto_cluster_execution_status_for(cluster: dict, detector: str) -> str:
    status = _auto_cluster_execution_status(cluster, detector=detector)
    # A user-promoted active cluster keeps its status even if
    # the detector lost auto_queue; detector policy only governs
    # machine-owned clusters.
    if cluster.get("user_modified") and cluster.get("execution_status") == EXECUTION_STATUS_ACTIVE:
        return EXECUTION_STATUS_ACTIVE
    return status


def _auto_cluster_content_changed(
    cluster: dict, member_ids: list[str], description: str, action: str
) -> bool:
    old_ids = set(coerce_sequence(cluster.get("issue_ids")))
    new_ids = set(member_ids)
    return (
        old_ids != new_ids
        or cluster.get("description") != description
        or cluster.get("action") != action
    )


def _update_existing_auto_cluster(
    cluster: dict,
    *,
    member_ids: list[str],
    description: str,
    action: str,
    now: str,
    detector: str,
) -> int:
    changes = 0
    if _auto_cluster_content_changed(cluster, member_ids, description, action):
        cluster["issue_ids"] = list(member_ids)
        cluster["description"] = description
        cluster["action"] = action
        cluster["updated_at"] = now
        changes = 1
    execution_status = _auto_cluster_execution_status_for(cluster, detector)
    if cluster.get("execution_status") != execution_status:
        cluster["execution_status"] = execution_status
        cluster["updated_at"] = now
        changes = 1
    if normalize_cluster_semantics(cluster, detector=detector):
        cluster["updated_at"] = now
        changes = 1
    return changes


def _create_auto_cluster(
    *,
    cluster_name: str,
    cluster_key: str,
    member_ids: list[str],
    description: str,
    action: str,
    now: str,
    detector: str,
    optional: bool,
) -> dict:
    new_cluster = {
        "name": cluster_name,
        "description": description,
        "issue_ids": list(member_ids),
        "created_at": now,
        "updated_at": now,
        "auto": True,
        "cluster_key": cluster_key,
        "action": action,
        "execution_status": _auto_cluster_execution_status(
            {"auto": True, "action": action},
            detector=detector,
        ),
        "user_modified": False,
    }
    if optional:
        new_cluster["optional"] = True
    normalize_cluster_semantics(new_cluster, detector=detector)
    return new_cluster


def _sync_auto_cluster(
    plan: PlanModel,
    clusters: dict,
    existing_by_key: dict[str, str],
    *,
    cluster_key: str,
    cluster_name: str,
    member_ids: list[str],
    description: str,
    action: str,
    now: str,
    detector: str = "",
    optional: bool = False,
) -> AutoClusterSyncResult:
    """Create/update one auto-cluster and report the mutation outcome.

    Mutates:
      - ``clusters`` (cluster create/update),
      - ``existing_by_key`` (cluster-key to name binding),
      - ``plan['overrides']`` (cluster ownership for each member issue).
    """
    changes = 0
    created = False
    existing_name = existing_by_key.get(cluster_key)
    if existing_name and existing_name in clusters:
        changes = _update_existing_auto_cluster(
            clusters[existing_name],
            member_ids=member_ids,
            description=description,
            action=action,
            now=now,
            detector=detector,
        )
    else:
        clusters[cluster_name] = _create_auto_cluster(
            cluster_name=cluster_name,
            cluster_key=cluster_key,
            member_ids=member_ids,
            description=description,
            action=action,
            now=now,
            detector=detector,
            optional=optional,
        )
        existing_by_key[cluster_key] = cluster_name
        changes = 1
        created = True

    overrides = coerce_mapping(plan["overrides"])
    current_name = existing_by_key.get(cluster_key, cluster_name)
    _set_member_cluster_overrides(overrides, member_ids, current_name, now)
    return AutoClusterSyncResult(
        cluster_name=current_name,
        changed=bool(changes),
        created=created,
        member_count=len(member_ids),
    )


def _maybe_sync_user_modified_cluster(
    plan: PlanModel,
    clusters: dict,
    existing_name: str | None,
    *,
    member_ids: list[str],
    now: str,
) -> int | None:
    if not existing_name or existing_name not in clusters:
        return None
    cluster = clusters[existing_name]
    if not cluster.get("user_modified"):
        return None
    return _sync_user_modified_cluster_members(
        plan,
        clusters=clusters,
        existing_name=existing_name,
        member_ids=member_ids,
        now=now,
    )


def _cluster_build_context(
    issue_data: dict, key: str, member_ids: list[str]
) -> tuple[str, DetectorMeta | None, list[dict], str | None]:
    rep = issue_data.get(member_ids[0], {})
    detector = rep.get("detector", "")
    meta = DETECTORS.get(detector)
    members = [issue_data[fid] for fid in member_ids if fid in issue_data]
    key_parts = key.split("::")
    subtype = key_parts[2] if len(key_parts) >= 3 else None
    return detector, meta, members, subtype


def _resolved_cluster_name(
    clusters: dict, cluster_name: str, key: str, member_ids: list[str]
) -> str:
    existing_cluster = clusters.get(cluster_name)
    if existing_cluster is not None and (
        not isinstance(existing_cluster, dict)
        or existing_cluster.get("cluster_key") != key
    ):
        return f"{cluster_name}-{len(member_ids)}"
    return cluster_name


def _nonempty_issue_ids(issues: dict) -> list[str]:
    return [
        issue_id
        for issue_id in issues
        if isinstance(issue_id, str) and issue_id
    ]


def sync_issue_clusters(
    plan: PlanModel,
    issues: dict,
    clusters: dict,
    existing_by_key: dict[str, str],
    active_auto_keys: set[str],
    now: str,
) -> int:
    """Group open issues by detector/subtype and sync auto-clusters."""
    changes = 0
    groups, issue_data = _group_clusterable_issues(
        issues,
        manual_member_ids=_manual_member_ids(clusters),
        protected_issue_ids=guarded_protected_ids(
            plan,
            candidates=_nonempty_issue_ids(issues),
        ),
    )

    for key, member_ids in groups.items():
        active_auto_keys.add(key)
        cluster_name = _cluster_name_from_key(key)
        detector, meta, members, subtype = _cluster_build_context(
            issue_data, key, member_ids
        )
        description = _generate_description(members, meta)
        action = _generate_action(meta, subtype)

        user_changes = _maybe_sync_user_modified_cluster(
            plan,
            clusters,
            existing_by_key.get(key),
            member_ids=member_ids,
            now=now,
        )
        if user_changes is not None:
            changes += user_changes
            continue

        cluster_name = _resolved_cluster_name(
            clusters, cluster_name, key, member_ids
        )
        sync_result = _sync_auto_cluster(
            plan,
            clusters,
            existing_by_key,
            cluster_key=key,
            cluster_name=cluster_name,
            member_ids=member_ids,
            description=description,
            action=action,
            now=now,
            detector=detector,
        )
        changes += int(sync_result.changed)
    return changes


__all__ = ["AutoClusterSyncResult", "sync_issue_clusters"]
