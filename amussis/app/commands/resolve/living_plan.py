"""Living-plan update helpers used by resolve command."""

from __future__ import annotations

import argparse
import logging
from pathlib import Path
from typing import NamedTuple

from amussis.app.commands.resolve.living_plan_helpers import (
    _blocks_step,
    _build_resolve_log_detail,
    _cluster_history_members,
    _move_resolved_cluster_members_to_end,
    _queue_is_drained,
    _reconcile_after_resolve,
    _resolved_id_cluster_candidates,
    _save_resolved_plan,
    _step_ref_sets as _helper_step_ref_sets,
    restore_resolved_cluster_members,
)
from amussis.app.commands.resolve.plan_load import warn_plan_load_degraded_once
from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.config import target_strict_for_state
from amussis.base.enums import Status
from amussis.base.exception_sets import PLAN_LOAD_EXCEPTIONS
from amussis.base.output.terminal import colorize
from amussis.engine.plan_state import EXECUTION_STATUS_DONE
from amussis.state_io import work_items_of
from amussis.engine.plan_state import plan_lock
from amussis.engine.plan_ops import (
    current_lifecycle_phase,
    invalidate_postflight_scan,
)
from amussis.engine.plan_ops import (
    append_log_entry,
    auto_complete_steps,
    purge_ids,
    reconcile_plan,
    sync_manual_cluster_statuses,
)
from amussis.engine.work_queue import queue_boundary_ready
from amussis.state_ops import (
    maybe_append_entered_planning,
    maybe_append_execution_drain,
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
    """Return resolved/open IDs plus review summary hashes used by action steps."""
    return _helper_step_ref_sets(state, resolved_ids, _blocks_step)


_restore_resolved_cluster_members = restore_resolved_cluster_members


class ClusterContext(NamedTuple):
    cluster_name: str | None
    cluster_completed: bool
    cluster_remaining: int


class LivingPlanMutation(NamedTuple):
    """In-memory living-plan update result; callers own persistence/output."""

    ctx: ClusterContext
    completed_clusters: list[str]
    phase_before: str
    purged: int
    queue_drained: bool
    step_messages: list[str]


def _affected_cluster_names(plan: dict, resolved_ids: list[str]) -> list[str]:
    """Return unique cluster names referenced by the resolved ids."""
    overrides = coerce_mapping(plan.get("overrides"))
    clusters = coerce_mapping(plan.get("clusters"))
    history = _cluster_history_members(plan)
    seen: set[str] = set()
    cluster_names: list[str] = []
    for resolved_id in resolved_ids:
        candidates = _resolved_id_cluster_candidates(
            overrides, clusters, history, resolved_id
        )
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


def _prepare_plan_in_memory(
    plan: dict, state: dict | None, all_resolved: list[str]
) -> tuple[ClusterContext, list[str], str, int]:
    if state is not None:
        _restore_resolved_cluster_members(plan, all_resolved)
    ctx = capture_cluster_context(plan, all_resolved, state=state)
    completed_clusters = _completed_cluster_names(plan, all_resolved, state=state)
    phase_before = current_lifecycle_phase(plan)
    purged = purge_ids(plan, all_resolved)
    if state is not None:
        _restore_resolved_cluster_members(plan, all_resolved)
        _move_resolved_cluster_members_to_end(plan, all_resolved)
    return ctx, completed_clusters, phase_before, purged


def _record_resolve_log(
    plan: dict,
    args: argparse.Namespace,
    all_resolved: list[str],
    attestation: str | None,
) -> None:
    log_detail = _build_resolve_log_detail(args, attestation)
    append_log_entry(
        plan,
        "resolve",
        issue_ids=all_resolved,
        actor="user",
        note=getattr(args, "note", None),
        detail=log_detail,
    )


def _auto_complete_plan_steps(
    plan: dict,
    state: dict | None,
    all_resolved: list[str],
    status: Status,
) -> list[str]:
    if status != Status.FIXED:
        return []
    resolved_refs, open_refs = _step_ref_sets(state, all_resolved)
    return list(
        auto_complete_steps(
            plan, resolved_refs=resolved_refs, open_refs=open_refs
        )
    )


def _refocus_cluster_after_complete(
    plan: dict,
    state: dict | None,
    ctx: ClusterContext,
    completed_clusters: list[str],
) -> None:
    if (
        ctx.cluster_name
        and ctx.cluster_name not in set(completed_clusters)
        and ctx.cluster_remaining > 0
        and _cluster_has_open_member(plan, state, ctx.cluster_name)
    ):
        plan["active_cluster"] = ctx.cluster_name


def _update_uncommitted_for_status(
    plan: dict, all_resolved: list[str], status: Status
) -> None:
    if status == Status.FIXED:
        add_uncommitted_issues(plan, all_resolved)
    elif status == Status.OPEN:
        purge_uncommitted_ids(plan, all_resolved)


def _append_resolve_progressions(
    plan: dict,
    state: dict | None,
    ctx: ClusterContext,
    all_resolved: list[str],
    phase_before: str,
) -> None:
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


def _apply_living_plan_mutation(
    plan: dict,
    *,
    args: argparse.Namespace,
    all_resolved: list[str],
    attestation: str | None,
    state: dict | None,
    state_file: Path | str | None,
) -> LivingPlanMutation:
    """Mutate a living plan in memory without locking, saving, or printing."""
    ctx, completed_clusters, phase_before, purged = _prepare_plan_in_memory(
        plan, state, all_resolved
    )
    _record_resolve_log(plan, args, all_resolved, attestation)
    step_messages = _auto_complete_plan_steps(plan, state, all_resolved, args.status)
    _complete_clusters(plan, state, completed_clusters, all_resolved)
    _refocus_cluster_after_complete(plan, state, ctx, completed_clusters)
    _update_uncommitted_for_status(plan, all_resolved, args.status)
    invalidated = invalidate_postflight_scan(
        plan, issue_ids=all_resolved, state=state
    )
    queue_drained = _queue_is_drained(
        plan, state, state_file, queue_boundary_ready
    )
    _reconcile_after_resolve(
        plan,
        state,
        args,
        invalidated=invalidated,
        queue_drained=queue_drained,
        target_strict_for_state=target_strict_for_state,
        reconcile_plan=reconcile_plan,
    )
    return LivingPlanMutation(
        ctx=ctx,
        completed_clusters=completed_clusters,
        phase_before=phase_before,
        purged=purged,
        queue_drained=queue_drained,
        step_messages=step_messages,
    )


def mutate_living_plan_in_memory(
    plan: dict,
    *,
    args: argparse.Namespace,
    all_resolved: list[str],
    attestation: str | None,
    state: dict | None = None,
    state_file: Path | str | None = None,
) -> LivingPlanMutation:
    """Apply living-plan bookkeeping to an embedded plan in memory."""
    return _apply_living_plan_mutation(
        plan,
        args=args,
        all_resolved=all_resolved,
        attestation=attestation,
        state=state,
        state_file=state_file,
    )


def _emit_step_messages(mutation: LivingPlanMutation) -> None:
    for message in mutation.step_messages:
        print(colorize(message, "green"))


def _emit_purge_summary(mutation: LivingPlanMutation) -> None:
    if mutation.purged:
        print(
            colorize(
                f"  Plan updated: {mutation.purged} item(s) removed from queue.",
                "dim",
            )
        )


def emit_living_plan_after_commit(
    mutation: LivingPlanMutation,
    *,
    plan: dict,
    state: dict | None,
    all_resolved: list[str],
    emit_steps: bool = True,
    emit_purge: bool = True,
) -> None:
    """Emit deferred living-plan output and progression after a commit."""
    if emit_steps:
        _emit_step_messages(mutation)
    if mutation.queue_drained:
        _append_resolve_progressions(
            plan, state, mutation.ctx, all_resolved, mutation.phase_before
        )
    if emit_purge:
        _emit_purge_summary(mutation)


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
            mutation = _apply_living_plan_mutation(
                plan,
                args=args,
                all_resolved=all_resolved,
                attestation=attestation,
                state=state,
                state_file=state_file,
            )
            _save_resolved_plan(plan, plan_path, save_transaction, save_plan)

        emit_living_plan_after_commit(
            mutation,
            plan=plan,
            state=state,
            all_resolved=all_resolved,
        )
        ctx = mutation.ctx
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
    "LivingPlanMutation",
    "capture_cluster_context",
    "emit_living_plan_after_commit",
    "mutate_living_plan_in_memory",
    "update_living_plan_after_resolve",
]
