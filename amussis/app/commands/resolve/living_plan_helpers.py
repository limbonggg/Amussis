"""Internal helpers for living-plan updates after resolve."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any, Protocol

from amussis.base.coercions import coerce_sequence
from amussis.base.config import operator_scope_overrides
from amussis.base.enums import Status
from amussis.base.exception_sets import CommandError
from amussis.engine.plan_ops import collect_known_issue_ids
from amussis.engine.plan_state import EXECUTION_STATUS_DONE


class _ClusterContextLike(Protocol):
    @property
    def cluster_name(self) -> str | None: ...


def _issue_refs(issue_id: str, issue: dict) -> set[str]:
    detail = issue.get("detail")
    if isinstance(detail, dict) and isinstance(detail.get("summary_hash"), str):
        return {issue_id, detail["summary_hash"]}
    return {issue_id}


def _blocks_step(issue: dict, issue_id: str, resolved_ids: list[str]) -> bool:
    return issue.get("status") in (
        Status.OPEN,
        Status.DEFERRED,
        Status.TRIAGED_OUT,
        Status.QUARANTINED,
    ) and issue_id not in resolved_ids


def _history_issue_ids(entry: dict) -> list[str]:
    return [
        issue_id
        for issue_id in coerce_sequence(entry.get("issue_ids")) or []
        if isinstance(issue_id, str)
    ]


def _history_entry(entry: dict) -> tuple[str, object, list[str]] | None:
    name = entry.get("cluster_name")
    action = entry.get("action")
    issue_ids = _history_issue_ids(entry)
    if not isinstance(name, str) or not issue_ids:
        return None
    return name, action, issue_ids


def _merge_history_members(
    members: dict[str, list[str]],
    member_sets: dict[str, set[str]],
    name: str,
    issue_ids: list[str],
) -> None:
    bucket = members.setdefault(name, [])
    seen_members = member_sets.setdefault(name, set())
    for issue_id in issue_ids:
        if issue_id not in seen_members:
            seen_members.add(issue_id)
            bucket.append(issue_id)


def _record_cluster_history_entry(
    entry: dict,
    members: dict[str, list[str]],
    member_sets: dict[str, set[str]],
    removed: dict[str, set[str]],
) -> None:
    parsed = _history_entry(entry)
    if parsed is None:
        return
    name, action, issue_ids = parsed
    if action in {"cluster_create", "cluster_add", "cluster_update"}:
        _merge_history_members(members, member_sets, name, issue_ids)
        removed.get(name, set()).difference_update(issue_ids)
    elif action == "cluster_remove" and entry.get("actor") == "user":
        removed.setdefault(name, set()).update(issue_ids)


def _active_cluster_candidates(clusters: dict, resolved_id: str) -> list[str]:
    return [
        name
        for name, cluster in clusters.items()
        if isinstance(cluster, dict)
        and cluster.get("execution_status") != EXECUTION_STATUS_DONE
        and resolved_id in coerce_sequence(cluster.get("issue_ids"))
    ]


def _history_cluster_candidates(
    clusters: dict, history: dict[str, list[str]], resolved_id: str
) -> list[str]:
    return [
        name
        for name, members in history.items()
        if resolved_id in members
        and not (clusters.get(name) or {}).get("execution_status")
        == EXECUTION_STATUS_DONE
    ]


def _resolved_id_cluster_candidates(
    overrides: dict,
    clusters: dict,
    history: dict[str, list[str]],
    resolved_id: str,
) -> list:
    override = overrides.get(resolved_id)
    cluster_name = override.get("cluster") if isinstance(override, dict) else None
    if cluster_name:
        return [cluster_name]
    candidates = _active_cluster_candidates(clusters, resolved_id)
    if not candidates:
        candidates = _history_cluster_candidates(clusters, history, resolved_id)
    return candidates


def _build_resolve_log_detail(
    args: argparse.Namespace, attestation: str | None
) -> dict[str, object]:
    log_detail: dict[str, object] = {
        "status": args.status,
        "attestation": attestation,
    }
    verdict = getattr(args, "verdict", None)
    if verdict is not None:
        log_detail["verdict"] = verdict
    verdict_reason = getattr(args, "verdict_reason", None)
    if verdict_reason is not None:
        log_detail["verdict_reason"] = verdict_reason
    return log_detail


def _queue_is_drained(
    plan: dict,
    state: dict | None,
    state_file: Path | str | None,
    queue_boundary_ready: Any,
) -> bool:
    if state is None:
        return False
    known_ids, unreadable_sibling = collect_known_issue_ids(
        Path(state_file) if state_file else None, state
    )
    return queue_boundary_ready(
        state,
        plan,
        other_state_ids=known_ids,
        has_unreadable_sibling=unreadable_sibling,
    )


def _operator_runtime_config(args: argparse.Namespace) -> Any:
    runtime_config = getattr(getattr(args, "runtime", None), "config", None)
    if runtime_config is not None:
        return runtime_config
    return operator_scope_overrides()


def _reconcile_after_resolve(
    plan: dict,
    state: dict | None,
    args: argparse.Namespace,
    *,
    invalidated: object,
    queue_drained: bool,
    target_strict_for_state: Any,
    reconcile_plan: Any,
) -> None:
    if state is None or not (invalidated or queue_drained):
        return
    target_strict = target_strict_for_state(
        state, config=_operator_runtime_config(args)
    )
    reconcile_plan(plan, state, target_strict=target_strict)


def _save_resolved_plan(
    plan: dict,
    plan_path: Path | None,
    save_transaction: Any,
    save_plan: Any,
) -> None:
    try:
        if save_transaction is not None:
            save_transaction(plan, plan_path)
        else:
            save_plan(plan, plan_path)
    except (OSError, ValueError) as exc:
        raise CommandError(f"could not save plan {plan_path}: {exc}") from exc


