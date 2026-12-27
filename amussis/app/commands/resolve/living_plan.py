"""Living-plan update helpers used by resolve command."""

from __future__ import annotations

import argparse
import logging
from pathlib import Path
from typing import NamedTuple

from amussis.app.commands.resolve.plan_load import warn_plan_load_degraded_once
from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.config import operator_scope_overrides, target_strict_for_state
from amussis.base.enums import Status
from amussis.base.exception_sets import CommandError, PLAN_LOAD_EXCEPTIONS
from amussis.base.output.terminal import colorize
from amussis.engine.plan_state import EXECUTION_STATUS_DONE
from amussis.state_io import work_items_of
from amussis.engine.plan_state import plan_lock
from amussis.engine.plan_ops import (
    current_lifecycle_phase,
    invalidate_postflight_scan,
)
from amussis.engine.plan_ops import collect_known_issue_ids, reconcile_plan
from amussis.engine.work_queue import queue_boundary_ready
from amussis.state_ops import (
    maybe_append_entered_planning,
    maybe_append_execution_drain,
)
from amussis.engine.plan_ops import (
    append_log_entry,
    auto_complete_steps,
    purge_ids,
    sync_manual_cluster_statuses,
)
from amussis.engine.plan_state import (
    add_uncommitted_issues,
    has_living_plan,
    load_plan,
    plan_path_for_state,
    purge_uncommitted_ids,
    save_plan,
)

_logger = logging.getLogger(__name__)
_RESOLVED_STATUSES = frozenset({Status.FIXED, Status.AUTO_RESOLVED, Status.WONTFIX, Status.FALSE_POSITIVE})


def _step_ref_sets(
    state: dict | None, resolved_ids: list[str]
) -> tuple[set[str] | None, set[str] | None]:
    """Return resolved/open IDs plus review summary hashes used by action steps.

    Without state there is no hash index; callers fall back to suffix matching.
    """
    if not isinstance(state, dict):
        return None, None
    resolved_refs = set(resolved_ids)
    open_refs: set[str] = set()
    for issue_id, raw_issue in (work_items_of(state)).items():
        issue: object = raw_issue
        if not isinstance(issue, dict):
            continue
        refs = {issue_id}
        detail = issue.get("detail")
        if isinstance(detail, dict) and isinstance(detail.get("summary_hash"), str):
            refs.add(detail["summary_hash"])
        if issue_id in resolved_refs:
            resolved_refs.update(refs)
        # Deferred/triaged-out/quarantined members block step completion
        # exactly like open ones — only resolved statuses count as done. The
        # ``open_refs`` set is therefore really "blocking refs".
        if (
            issue.get("status")
            in (
                Status.OPEN,
                Status.DEFERRED,
                Status.TRIAGED_OUT,
                Status.QUARANTINED,
            )
            and issue_id not in resolved_ids
        ):
            open_refs.update(refs)
    return resolved_refs, open_refs


def _cluster_history_members(plan: dict) -> dict[str, list[str]]:
    """Return each cluster's historical members from the execution log."""
    members: dict[str, list[str]] = {}
    member_sets: dict[str, set[str]] = {}
    removed: dict[str, set[str]] = {}
    for entry in coerce_sequence(plan.get("execution_log")) or []:
        if not isinstance(entry, dict):
            continue
        name = entry.get("cluster_name")
        action = entry.get("action")
        issue_ids = [
            issue_id
            for issue_id in coerce_sequence(entry.get("issue_ids")) or []
            if isinstance(issue_id, str)
        ]
        if not isinstance(name, str) or not issue_ids:
            continue
        if action in {"cluster_create", "cluster_add", "cluster_update"}:
            bucket = members.setdefault(name, [])
            seen_members = member_sets.setdefault(name, set())
            for issue_id in issue_ids:
                if issue_id not in seen_members:
                    seen_members.add(issue_id)
                    bucket.append(issue_id)
            removed.get(name, set()).difference_update(issue_ids)
        elif action == "cluster_remove" and entry.get("actor") == "user":
            removed.setdefault(name, set()).update(issue_ids)
    for name, gone in removed.items():
        members[name] = [
            issue_id for issue_id in members.get(name, []) if issue_id not in gone
        ]
    return members


def _restore_resolved_cluster_members(
    plan: dict, resolved_ids: list[str], cluster_names: list[str] | None = None
) -> list[str]:
    """Re-add resolved members so normalization keeps the packet's history."""
    history = _cluster_history_members(plan)
    resolved_set = set(resolved_ids)
    targeted = (
        list(cluster_names)
        if cluster_names is not None
        else [
            name
            for name, members in history.items()
            if any(issue_id in resolved_set for issue_id in members)
        ]
    )
    restored: dict[str, list[str]] = {}
    for name in targeted:
        cluster = (coerce_mapping(plan.get("clusters"))).get(name)
        if not isinstance(cluster, dict):
            continue
        existing = list(coerce_sequence(cluster.get("issue_ids")))
        existing_set = set(existing)
        candidates = [
            issue_id
            for issue_id in [*(history.get(name, [])), *resolved_ids]
            if issue_id not in existing_set
        ]
        missing = list(dict.fromkeys(candidates))
        if not missing:
            continue
        cluster["issue_ids"] = existing + missing
        restored[name] = missing
    for name, issue_ids in restored.items():
        append_log_entry(
            plan,
            "cluster_add",
            issue_ids=issue_ids,
            cluster_name=name,
            actor="system",
        )
    return list(restored)


def _move_resolved_cluster_members_to_end(
    plan: dict, resolved_ids: list[str]
) -> None:
    """Keep resolved packets' members as history, after the remaining work."""
    resolved = set(resolved_ids)
    for cluster in (coerce_mapping(plan.get("clusters"))).values():
        if not isinstance(cluster, dict):
            continue
        ids = coerce_sequence(cluster.get("issue_ids"))
        if not any(issue_id in resolved for issue_id in ids):
            continue
        cluster["issue_ids"] = [
            issue_id for issue_id in ids if issue_id not in resolved
        ] + [issue_id for issue_id in ids if issue_id in resolved]


class ClusterContext(NamedTuple):
    cluster_name: str | None
    cluster_completed: bool
    cluster_remaining: int


def _affected_cluster_names(plan: dict, resolved_ids: list[str]) -> list[str]:
    """Return unique cluster names referenced by the resolved ids."""
    overrides = coerce_mapping(plan.get("overrides"))
    clusters = coerce_mapping(plan.get("clusters"))
    history = _cluster_history_members(plan)
    seen: set[str] = set()
    cluster_names: list[str] = []
    for resolved_id in resolved_ids:
        override = overrides.get(resolved_id)
        cluster_name = override.get("cluster") if isinstance(override, dict) else None
        candidates = [cluster_name] if cluster_name else [
            name
            for name, cluster in clusters.items()
            if isinstance(cluster, dict)
            and cluster.get("execution_status") != EXECUTION_STATUS_DONE
            and resolved_id in (coerce_sequence(cluster.get("issue_ids")))
        ]
        if not candidates:
            candidates = [
                name
                for name, members in history.items()
                if resolved_id in members
                and not (clusters.get(name) or {}).get("execution_status")
                == EXECUTION_STATUS_DONE
            ]
        for candidate in candidates:
            if candidate in seen:
                continue
            seen.add(candidate)
            cluster_names.append(candidate)
    return cluster_names


def _remaining_cluster_ids(
    cluster: dict, resolved_ids: list[str], state: dict | None
) -> set[str]:
    current_ids = set(coerce_sequence(cluster.get("issue_ids")))
    if state is None:
        return current_ids - set(resolved_ids)
    issues = work_items_of(state) or coerce_mapping(state.get("issues"))
    return {
        issue_id
        for issue_id in current_ids
        if not isinstance(issues.get(issue_id), dict)
        or issues[issue_id].get("status") not in _RESOLVED_STATUSES
    }


def _completed_cluster_names(
    plan: dict, resolved_ids: list[str], *, state: dict | None = None
) -> list[str]:
    """Return affected clusters with no unresolved members in current state."""
    clusters = coerce_mapping(plan.get("clusters"))
    completed: list[str] = []
    for cluster_name in _affected_cluster_names(plan, resolved_ids):
        cluster = clusters.get(cluster_name)
        if not isinstance(cluster, dict) or cluster.get("execution_status") == EXECUTION_STATUS_DONE:
            continue
        if _remaining_cluster_ids(cluster, resolved_ids, state):
            continue
        completed.append(cluster_name)
    return completed


def capture_cluster_context(
    plan: dict, resolved_ids: list[str], *, state: dict | None = None
) -> ClusterContext:
    """Determine cluster membership for resolved issues before purge."""
    clusters = coerce_mapping(plan.get("clusters"))
    cluster_name = next(iter(_affected_cluster_names(plan, resolved_ids)), None)
    if not cluster_name or cluster_name not in clusters:
        return ClusterContext(
            cluster_name=None, cluster_completed=False, cluster_remaining=0
        )
    remaining = _remaining_cluster_ids(clusters[cluster_name], resolved_ids, state)
    return ClusterContext(
        cluster_name=cluster_name,
        cluster_completed=len(remaining) == 0,
        cluster_remaining=len(remaining),
    )


def _cluster_has_open_member(
    plan: dict, state: dict | None, cluster_name: str
) -> bool:
    """Return whether a cluster still contains an open state work item."""
    if state is None:
        return False
    cluster = (coerce_mapping(plan.get("clusters"))).get(cluster_name)
    if not isinstance(cluster, dict):
        return False
    issues: object = work_items_of(state) or coerce_mapping(state.get("issues"))
    if not isinstance(issues, dict):
        return False
    # Focus retention follows incompletion, not openness: this
    # runs mid-resolve-batch (``cluster_remaining > 0`` guard at the
    # call site), so any member that is not resolved — open, deferred,
    # or absent from state (absence blocks completion, matching the
    # shared sync rule) — keeps the batch focused. A cluster whose
    # members are all resolved returns False and focus clears.
    from amussis.base.enums import resolved_statuses

    resolved = resolved_statuses()
    for issue_id in coerce_sequence(cluster.get("issue_ids")):
        issue = issues.get(issue_id)
        if not isinstance(issue, dict):
            return True
        if issue.get("status") not in resolved:
            return True
    return False


def _complete_clusters(
    plan: dict,
    state: dict | None,
    completed_clusters: list[str],
    all_resolved: list[str],
) -> None:
    if state is not None:
        # Canonical completion via the shared sync, scoped to the
        # clusters this resolve actually completed per the
        # pre-purge snapshot (manual + epic completion; epic
        # reactivation excluded). Only those transitions happen
        # here — an unrelated historical cluster sharing a
        # resolved member, or a stale cluster elsewhere, waits
        # for its own write door or the scan reconcile. The sync
        # logs full member lists (scan-consistent); the resolve
        # entry above already records the resolved ids. Without
        # state (direct-helper tests) keep the legacy transition.
        if completed_clusters:
            synced_completed, _ = sync_manual_cluster_statuses(
                plan,
                state,
                actor="user",
                include_epic=True,
                only_names=set(completed_clusters),
            )
            if plan.get("active_cluster") in set(synced_completed):
                plan["active_cluster"] = None
    elif completed_clusters:
        for cluster_name in completed_clusters:
            append_log_entry(
                plan,
                "cluster_done",
                issue_ids=all_resolved,
                cluster_name=cluster_name,
                actor="user",
            )
            plan["clusters"][cluster_name]["execution_status"] = (
                EXECUTION_STATUS_DONE
            )
        if plan.get("active_cluster") in set(completed_clusters):
            plan["active_cluster"] = None


def update_living_plan_after_resolve(
    *,
    args: argparse.Namespace,
    all_resolved: list[str],
    attestation: str | None,
    state: dict | None = None,
    state_file: Path | str | None = None,
    save_transaction=None,
) -> tuple[dict | None, ClusterContext]:
    """Apply resolve side effects to the living plan when it exists.

    ``save_transaction`` is the invocation's :class:`PlanSaveTransaction` when
    the caller already wrote the plan (a mixed ``plan resolve`` batch whose
    synthetic half saved under the plan lock). Routing this save through it
    keeps ``plan.json.bak`` at the pre-invocation document; without it the
    living-plan save rotates a second time over the workflow intermediate.
    """
    plan_path = plan_path_for_state(Path(state_file)) if state_file else None
    plan = None
    ctx = ClusterContext(
        cluster_name=None, cluster_completed=False, cluster_remaining=0
    )
    try:
        with plan_lock(plan_path):
            if not has_living_plan(plan_path):
                return None, ctx
            plan = load_plan(plan_path)
            if state is not None:
                _restore_resolved_cluster_members(plan, all_resolved)
            ctx = capture_cluster_context(plan, all_resolved, state=state)
            completed_clusters = _completed_cluster_names(
                plan, all_resolved, state=state
            )
            phase_before = current_lifecycle_phase(plan)
            purged = purge_ids(plan, all_resolved)
            if state is not None:
                _restore_resolved_cluster_members(plan, all_resolved)
                _move_resolved_cluster_members_to_end(plan, all_resolved)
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
            append_log_entry(
                plan,
                "resolve",
                issue_ids=all_resolved,
                actor="user",
                note=getattr(args, "note", None),
                detail=log_detail,
            )
            if args.status == Status.FIXED:
                resolved_refs, open_refs = _step_ref_sets(state, all_resolved)
                step_messages = auto_complete_steps(
                    plan, resolved_refs=resolved_refs, open_refs=open_refs
                )
                for msg in step_messages:
                    print(colorize(msg, "green"))
            _complete_clusters(plan, state, completed_clusters, all_resolved)
            # Focus returns to the ctx cluster whenever it survives with open
            # members — including when this resolve completed a *sibling*
            # cluster. Only the ctx cluster's own completion suppresses the
            # re-focus; keying the suppression on ``completed_clusters``
            # being non-empty stranded the surviving ctx cluster unfocused
            # whenever any other cluster completed in the same resolve.
            if (
                ctx.cluster_name
                and ctx.cluster_name not in set(completed_clusters)
                and ctx.cluster_remaining > 0
                and _cluster_has_open_member(plan, state, ctx.cluster_name)
            ):
                plan["active_cluster"] = ctx.cluster_name
            if args.status == Status.FIXED:
                add_uncommitted_issues(plan, all_resolved)
            elif args.status == Status.OPEN:
                purge_uncommitted_ids(plan, all_resolved)
            invalidated = invalidate_postflight_scan(
                plan, issue_ids=all_resolved, state=state
            )
            queue_drained = False
            if state is not None:
                known_ids, unreadable_sibling = collect_known_issue_ids(
                    Path(state_file) if state_file else None, state
                )
                queue_drained = queue_boundary_ready(
                    state,
                    plan,
                    other_state_ids=known_ids,
                    has_unreadable_sibling=unreadable_sibling,
                )
            if state is not None and (invalidated or queue_drained):
                runtime_config = getattr(
                    getattr(args, "runtime", None), "config", None
                )
                operator_config = (
                    runtime_config
                    if runtime_config is not None
                    else operator_scope_overrides()
                )
                target_strict = target_strict_for_state(
                    state, config=operator_config
                )
                reconcile_plan(plan, state, target_strict=target_strict)
            try:
                if save_transaction is not None:
                    save_transaction(plan, plan_path)
                else:
                    save_plan(plan, plan_path)
            except (OSError, ValueError) as exc:
                raise CommandError(
                    f"could not save plan {plan_path}: {exc}"
                ) from exc

        if queue_drained:
            try:
                maybe_append_execution_drain(
                    state or {},
                    plan,
                    trigger_action="resolve",
                    issue_ids=all_resolved,
                    cluster_name=ctx.cluster_name,
                    phase_before=phase_before,
                    source_command="resolve",
                )
                maybe_append_entered_planning(
                    state,
                    plan,
                    source_command="resolve",
                    trigger_action="resolve",
                    issue_ids=all_resolved,
                    phase_before=phase_before,
                )
            except Exception:
                _logger.warning(
                    "Failed to append progression event after resolve", exc_info=True
                )

        if purged:
            print(
                colorize(f"  Plan updated: {purged} item(s) removed from queue.", "dim")
            )
    except PLAN_LOAD_EXCEPTIONS as exc:
        _logger.debug("plan update failed after resolve", exc_info=True)
        warn_plan_load_degraded_once(
            command_label="resolve",
            error_kind=exc.__class__.__name__,
            behavior="Living-plan queue metadata could not be updated after resolve.",
        )
    return plan, ctx


__all__ = [
    "ClusterContext",
    "capture_cluster_context",
    "update_living_plan_after_resolve",
]
