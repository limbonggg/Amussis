"""Private helpers for canonical cluster mutations."""

from __future__ import annotations

from collections.abc import Mapping

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.enums import Status
from amussis.engine._plan.operations.cluster.semantics import (
    EXECUTION_STATUS_ACTIVE,
    EXECUTION_STATUS_DONE,
    cluster_is_active,
    infer_cluster_execution_status,
)
from amussis.engine._plan.operations.meta import append_log_entry
from amussis.engine.contracts.plan_types import EPIC_PREFIX, PlanModel
from amussis.engine._plan.schema.skip_policy import skip_kind_state_status

_DURABLE_SKIP_STATUSES = frozenset({Status.FALSE_POSITIVE, Status.WONTFIX})


def _has_durable_skip(plan: PlanModel, issue_id: str) -> bool:
    entry = coerce_mapping(plan["skipped"]).get(issue_id, {})
    return skip_kind_state_status(str(entry.get("kind", ""))) in _DURABLE_SKIP_STATUSES


def _remove_member_ids(member_ids: list[str], issue_ids: list[str]) -> int:
    remove_counts: dict[str, int] = {}
    for fid in issue_ids:
        remove_counts[fid] = remove_counts.get(fid, 0) + 1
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
    return count


def _filter_step_refs(step: dict, removed_ids: set[str]) -> None:
    refs = step.get("issue_refs")
    if not isinstance(refs, list):
        return
    filtered_refs = [
        ref for ref in refs if isinstance(ref, str) and ref not in removed_ids
    ]
    if filtered_refs != refs:
        step["issue_refs"] = filtered_refs


def _filter_cluster_step_refs(
    cluster: Mapping[str, object], removed_ids: set[str]
) -> None:
    steps = cluster.get("action_steps")
    if not isinstance(steps, list):
        return
    for step in steps:
        if not isinstance(step, dict):
            continue
        _filter_step_refs(step, removed_ids)


def _cluster_issue_list(cluster: dict) -> list[str] | None:
    issue_ids = coerce_sequence(cluster.get("issue_ids"))
    if not issue_ids:
        return None
    issue_list = [fid for fid in issue_ids if isinstance(fid, str)]
    if len(issue_list) != len(issue_ids):
        return None
    return issue_list


def _all_members_resolved(
    plan: PlanModel,
    issues: dict,
    issue_list: list[str],
    resolved: frozenset[str],
) -> bool:
    return all(
        fid in issues
        and (
            coerce_mapping(issues.get(fid)).get("status") in resolved
            or _has_durable_skip(plan, fid)
        )
        for fid in issue_list
    )


def _actionable_members(plan: PlanModel, issues: dict, issue_list: list[str]) -> list[str]:
    return [
        fid
        for fid in issue_list
        if coerce_mapping(issues.get(fid)).get("status") == Status.OPEN
        and not _has_durable_skip(plan, fid)
    ]


def _complete_active_cluster(
    plan: PlanModel,
    cluster: dict,
    issues: dict,
    issue_list: list[str],
    *,
    name: str,
    actor: str,
    resolved: frozenset[str],
) -> bool:
    if not _all_members_resolved(plan, issues, issue_list, resolved):
        return False
    cluster["execution_status"] = EXECUTION_STATUS_DONE
    append_log_entry(
        plan,
        "cluster_done",
        issue_ids=issue_list,
        cluster_name=name,
        actor=actor,
        detail={"reason": "all items resolved in state"},
    )
    if plan.get("active_cluster") == name:
        plan["active_cluster"] = None
    return True


def _reactivate_done_cluster(
    plan: PlanModel,
    cluster: dict,
    issues: dict,
    issue_list: list[str],
    *,
    name: str,
    actor: str,
    is_epic: bool,
) -> bool:
    if is_epic or infer_cluster_execution_status(cluster) != EXECUTION_STATUS_DONE:
        return False
    actionable = _actionable_members(plan, issues, issue_list)
    if not actionable:
        return False
    cluster["execution_status"] = EXECUTION_STATUS_ACTIVE
    append_log_entry(
        plan,
        "cluster_reactivated",
        issue_ids=actionable,
        cluster_name=name,
        actor=actor,
        detail={"reason": "cluster members actionable again"},
    )
    return True


def _sync_one_manual_cluster(
    plan: PlanModel,
    cluster: dict,
    issues: dict,
    name: str,
    *,
    actor: str,
    include_epic: bool,
    resolved: frozenset[str],
) -> tuple[bool, bool]:
    is_epic = name.startswith(EPIC_PREFIX)
    if cluster.get("auto") or (is_epic and not include_epic):
        return False, False
    issue_list = _cluster_issue_list(cluster)
    if issue_list is None:
        return False, False
    if cluster_is_active(cluster):
        completed = _complete_active_cluster(
            plan,
            cluster,
            issues,
            issue_list,
            name=name,
            actor=actor,
            resolved=resolved,
        )
        return completed, False
    reactivated = _reactivate_done_cluster(
        plan,
        cluster,
        issues,
        issue_list,
        name=name,
        actor=actor,
        is_epic=is_epic,
    )
    return False, reactivated
