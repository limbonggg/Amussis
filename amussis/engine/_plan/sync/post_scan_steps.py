"""Cohesive steps of the locked post-scan plan reconciliation.

:mod:`amussis.engine._plan.sync.post_scan` owns the public policy, the plan
lock and the state I/O seams. This module holds the individual in-lock
operations the transaction runs in order, each taking the seams it calls as
parameters so the policy module keeps its monkeypatchable surface and log
channel while the locked body reads phase by phase.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from amussis.base.config import target_strict_score_from_config
from amussis.base.coercions import coerce_mapping
from amussis.base.exception_sets import PLAN_LOAD_EXCEPTIONS
from amussis.engine._plan.lifecycle.mode import carry_forward_subjective_review
from amussis.engine._plan.operations.state_surface import (
    refresh_scan_history_scores,
    work_items_of,
)
from amussis.engine._plan.operations.workflow_resolution import lifecycle_scan_count
from amussis.engine._plan.schema import empty_plan
from amussis.engine.contracts.plan_types import PlanModel
from amussis.engine.contracts.state_types import StateModel
from amussis.engine.contracts.state_reads import scan_path_of
from amussis.engine.plan_state import plan_has_content

if TYPE_CHECKING:
    from amussis.engine._plan.persistence import PlanLoadStatus
    from amussis.engine._plan.sync.pipeline import ReconcileResult


@dataclass(frozen=True)
class BoundaryPipelineOutcome:
    """What the boundary pipeline and cycle-meta tick contributed."""

    result: ReconcileResult | None
    postflight_changed: bool
    dirty: bool


@dataclass(frozen=True)
class PersistedReconciliation:
    """Post-save plan and outcome fields after an optional rollback."""

    plan: PlanModel
    result: ReconcileResult | None
    resurfaced_count: int
    rescan_reset_count: int
    postflight_changed: bool
    dirty: bool
    save_succeeded: bool
    rolled_back: bool


def snapshot_issue_statuses(state: StateModel) -> dict[str, Any]:
    """Map every work-item id to its current status."""
    return {
        fid: issue.get("status")
        for fid, issue in (
            work_items_of(state) or coerce_mapping(state.get("issues"))
        ).items()
    }


def load_reconciliation_plan(
    state: StateModel,
    *,
    plan_path: Path | None,
    state_path: Path | None,
    resolve_status: Callable[[Path | None], PlanLoadStatus],
    logger: logging.Logger,
) -> tuple[PlanModel, dict[str, list[str]] | None] | None:
    """Load and adopt the plan the scan reconciles; ``None`` on load failure."""
    embedded = state.get("plan")
    plan = embedded if isinstance(embedded, dict) else empty_plan()
    candidate = plan_path or state_path
    try:
        status = resolve_status(candidate)
    except PLAN_LOAD_EXCEPTIONS as exc:
        logger.warning("Plan reconciliation skipped (load failed): %s", exc)
        return None
    if not plan_has_content(plan) and status.plan is not None:
        plan = status.plan
    state["plan"] = plan
    return plan, status.raw_members


def apply_force_rescan_prelude(
    plan: PlanModel,
    state: StateModel,
    *,
    phase_before: str | None,
    force_rescan: bool,
    on_boundary_verdict: Callable[[bool], None],
    reset_cycle: Callable[[PlanModel], int],
) -> tuple[bool, int, bool]:
    """Announce and apply the attested ``--force-rescan`` cycle reset.

    Returns ``(boundary_announced, rescan_reset_count, dirty)``. The verdict is
    known upfront here, so announce it before the carry-forward below reads the
    folded lifecycle count; the post-structural announcement is skipped.
    """
    boundary_announced = False
    if force_rescan:
        on_boundary_verdict(True)
        boundary_announced = True
    rescan_reset_count = reset_cycle(plan) if force_rescan else 0
    dirty = rescan_reset_count > 0
    if force_rescan and phase_before == "plan":
        old_postflight_scan_count = None
        refresh_state = plan.get("refresh_state")
        if isinstance(refresh_state, dict):
            old_postflight_scan_count = refresh_state.get(
                "postflight_scan_completed_at_scan_count"
            )
        if carry_forward_subjective_review(
            plan,
            old_postflight_scan_count=old_postflight_scan_count,
            # Folded dialect: deferred scans never enter lifecycle markers.
            new_scan_count=lifecycle_scan_count(state),
        ):
            dirty = True
    return boundary_announced, rescan_reset_count, dirty


def compute_boundary_crossed(
    state: StateModel,
    plan: PlanModel,
    *,
    known_ids: set[str] | None,
    has_unreadable_sibling: bool,
    force_rescan: bool,
) -> bool:
    """Whether the post-structural scan crosses the work-queue boundary."""
    # Imported here: the work_queue facade reaches plan sync modules that
    # load this package during initialization, so a top-level import cycles.
    from amussis.engine.work_queue import queue_boundary_ready

    return (
        queue_boundary_ready(
            state,
            plan,
            other_state_ids=known_ids,
            has_unreadable_sibling=has_unreadable_sibling,
        )
        or force_rescan
    )


def refresh_statistics_on_status_change(
    state: StateModel,
    *,
    statuses_before: dict[str, Any],
    statuses_after: dict[str, Any],
    config: Any,
    persist_state: Callable[[], None] | None,
    recompute: Callable[..., None],
) -> bool:
    """Refresh status-derived scores when issue statuses changed; persist.

    Returns whether a status change was seen so the caller can mark the plan
    dirty when the change landed after the first sync.
    """
    if statuses_after == statuses_before:
        return False
    recompute(
        state,
        scan_path=scan_path_of(state),
        subjective_integrity_target=target_strict_score_from_config(config),
    )
    refresh_scan_history_scores(state)
    # Persist the status sync before the plan is written: a failed plan save
    # must not leave a plan that describes a state the file does not hold.
    # No status change means nothing changed since the scan's own save, so
    # there is nothing to write here.
    if persist_state is not None:
        persist_state()
    return True


def run_boundary_pipeline(
    plan: PlanModel,
    state: StateModel,
    *,
    boundary_crossed: bool,
    force_rescan: bool,
    config: Any,
    known_ids: set[str] | None,
    has_unreadable_sibling: bool,
    reconcile: Callable[..., ReconcileResult],
    sync_cycle_meta: Callable[[PlanModel, StateModel, bool], tuple[bool, bool]],
) -> BoundaryPipelineOutcome:
    """Run the boundary pipeline and cycle-meta tick under the held lock."""
    result: ReconcileResult | None = None
    dirty = False
    if boundary_crossed:
        result = reconcile(
            plan,
            state,
            target_strict=target_strict_score_from_config(config),
            force_rescan=force_rescan,
            defer_if_subjective_queued=True,
            known_ids=known_ids,
            has_unreadable_sibling=has_unreadable_sibling,
        )
        dirty = result.dirty
    meta_changed, postflight_changed = sync_cycle_meta(plan, state, boundary_crossed)
    return BoundaryPipelineOutcome(
        result=result,
        postflight_changed=postflight_changed,
        dirty=meta_changed or postflight_changed or dirty,
    )


def _rollback_failed_save(
    state: StateModel,
    target_path: Path | None,
    exc: BaseException,
    *,
    persist_state: Callable[[], None] | None,
    restore_state_fn: Callable[[StateModel, Path | None], bool],
    emit_warning_fn: Callable[[str], None],
) -> bool | None:
    if not isinstance(exc, OSError):
        emit_warning_fn(f"Plan reconciliation could not be saved: {exc}")
    if restore_state_fn(state, target_path):
        return True
    # Only an enclosing scan transaction can leak the undo.
    if persist_state is not None:
        return None
    return False


def _restored_plan_or_empty(state: StateModel) -> PlanModel:
    restored_plan = state.get("plan")
    return restored_plan if isinstance(restored_plan, dict) else empty_plan()


def persist_reconciled_plan(
    *,
    state: StateModel,
    plan: PlanModel,
    plan_path: Path | None,
    state_path: Path | None,
    persist_state: Callable[[], None] | None,
    result: ReconcileResult | None,
    resurfaced_count: int,
    rescan_reset_count: int,
    postflight_changed: bool,
    dirty: bool,
    save_state_fn: Callable[..., None],
    restore_state_fn: Callable[[StateModel, Path | None], bool],
    emit_warning_fn: Callable[[str], None],
    logger: logging.Logger,
) -> PersistedReconciliation:
    """Save dirty reconciliation results and roll back a failed write."""
    save_succeeded = False
    rolled_back = False
    if dirty:
        target_path = state_path or plan_path
        try:
            if target_path is not None:
                save_state_fn(
                    state,
                    target_path,
                    rotate_backup=False,
                    stats_fresh=True,
                )
            save_succeeded = True
        except (*PLAN_LOAD_EXCEPTIONS, TypeError) as exc:
            logger.warning("Plan reconciliation save failed: %s", exc)
            rollback = _rollback_failed_save(
                state,
                target_path,
                exc,
                persist_state=persist_state,
                restore_state_fn=restore_state_fn,
                emit_warning_fn=emit_warning_fn,
            )
            if rollback is None:
                raise
            if rollback:
                plan = _restored_plan_or_empty(state)
                result = None
                resurfaced_count = rescan_reset_count = 0
                postflight_changed = dirty = False
                rolled_back = True
    return PersistedReconciliation(
        plan=plan,
        result=result,
        resurfaced_count=resurfaced_count,
        rescan_reset_count=rescan_reset_count,
        postflight_changed=postflight_changed,
        dirty=dirty,
        save_succeeded=save_succeeded,
        rolled_back=rolled_back,
    )


__all__ = [
    "BoundaryPipelineOutcome",
    "PersistedReconciliation",
    "apply_force_rescan_prelude",
    "compute_boundary_crossed",
    "load_reconciliation_plan",
    "persist_reconciled_plan",
    "refresh_statistics_on_status_change",
    "run_boundary_pipeline",
    "snapshot_issue_statuses",
]
