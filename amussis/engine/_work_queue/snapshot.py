"""Canonical queue snapshot for phase and visibility decisions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import cast

from amussis.base.config import DEFAULT_TARGET_STRICT_SCORE
from amussis.engine._plan.lifecycle import LifecycleSignals, derive_display_phase
from amussis.engine._work_queue.snapshot_helpers import (
    _UNSET,
    _PhaseInputs,
    _execution_ids,
    _fresh_boundary_with_plan,
    _objective_backlog_count,
    _objective_execution_count,
    _phase_inputs_for_plan,
    _plan_lifecycle_state,
    _queue_backed_or,
    _resolve_effective_plan,
    _resolve_effective_scan_path,
    _resolve_option_value,
    _review_postflight_items,
    _scan_phase_items,
    _suppress_postflight_signals,
)
from amussis.engine._work_queue.snapshot_partitions import (
    _build_item_partitions,
    _option_value,
    _Partitions,
)
from amussis.engine._work_queue.types import WorkQueueItem
from amussis.engine.contracts.state_reads import subjective_synthesis_suppressed
from amussis.engine.contracts.state_types import StateModel
from amussis.engine.plan_state import (
    PlanModel,
    live_planned_queue_ids as _live_planned_queue_ids,
)

@dataclass(frozen=True)
class QueueSnapshot:
    """Canonical queue facts and partitions for one invocation."""

    phase: str
    all_objective_items: tuple[WorkQueueItem, ...]
    all_initial_review_items: tuple[WorkQueueItem, ...]
    all_postflight_assessment_items: tuple[WorkQueueItem, ...]
    all_postflight_review_items: tuple[WorkQueueItem, ...]
    all_scan_items: tuple[WorkQueueItem, ...]
    all_postflight_workflow_items: tuple[WorkQueueItem, ...]
    all_postflight_triage_items: tuple[WorkQueueItem, ...]
    execution_items: tuple[WorkQueueItem, ...]
    backlog_items: tuple[WorkQueueItem, ...]
    objective_in_scope_count: int
    planned_objective_count: int
    objective_execution_count: int
    objective_backlog_count: int
    subjective_initial_count: int
    assessment_postflight_count: int
    subjective_postflight_count: int
    workflow_postflight_count: int
    triage_pending_count: int
    has_unplanned_objective_blockers: bool
    plan_tracks_work: bool = False


def _phase_for_snapshot(
    plan: PlanModel | None,
    *,
    fresh_boundary: bool,
    initial_review_items: list[WorkQueueItem],
    anchored_execution_items: list[WorkQueueItem],
    explicit_queue_items: list[WorkQueueItem],
    scan_items: list[WorkQueueItem],
    postflight_assessment_items: list[WorkQueueItem],
    postflight_review_items: list[WorkQueueItem],
    postflight_workflow_items: list[WorkQueueItem],
    triage_items: list[WorkQueueItem],
    reassessment_blockers: list[WorkQueueItem] | None = None,
    subjective_suppressed: bool = False,
) -> str:
    from amussis.engine.plan_ops import has_promoted_execution_candidate

    has_execution = bool(anchored_execution_items or explicit_queue_items)
    execution_ids = _execution_ids(anchored_execution_items, explicit_queue_items)
    raw_phase, persisted_phase = _plan_lifecycle_state(plan)
    if subjective_suppressed:
        # Subjective lanes never outrank mechanical work under an
        # objective/CI profile, whatever phase was persisted before.
        initial_review_items = []
        postflight_assessment_items = []
    suppress_postflight_signals = _suppress_postflight_signals(
        has_execution, subjective_suppressed, persisted_phase, raw_phase
    )
    prefer_scan = raw_phase == "execute" and not has_execution
    if suppress_postflight_signals:
        postflight_assessment_items = []
        postflight_review_items = []
        postflight_workflow_items = []
        triage_items = []
        reassessment_blockers = []

    return _derive_display_phase(
        fresh_boundary=fresh_boundary,
        initial_review_items=initial_review_items,
        anchored_execution_items=anchored_execution_items,
        explicit_queue_items=explicit_queue_items,
        scan_items=scan_items,
        prefer_scan=prefer_scan,
        postflight_assessment_items=postflight_assessment_items,
        postflight_review_items=postflight_review_items,
        postflight_workflow_items=postflight_workflow_items,
        triage_items=triage_items,
        has_reassessment_blockers=bool(reassessment_blockers),
        has_promoted_execution=has_promoted_execution_candidate(
            plan,
            execution_ids,
        ),
    )


def _derive_display_phase(
    *,
    fresh_boundary: bool,
    initial_review_items: list[WorkQueueItem],
    anchored_execution_items: list[WorkQueueItem],
    explicit_queue_items: list[WorkQueueItem],
    scan_items: list[WorkQueueItem],
    prefer_scan: bool,
    postflight_assessment_items: list[WorkQueueItem],
    postflight_review_items: list[WorkQueueItem],
    postflight_workflow_items: list[WorkQueueItem],
    triage_items: list[WorkQueueItem],
    has_reassessment_blockers: bool,
    has_promoted_execution: bool,
) -> str:
    """Derive the display phase from queue item partitions.

    Keep this equivalent to ``pipeline._resolve_reconcile_display_phase`` for
    materialized plan states. See ``test_phase_derivation_equivalence_matrix``.
    """
    return derive_display_phase(
        LifecycleSignals(
            has_initial_review=bool(initial_review_items),
            has_postflight_assessment=bool(postflight_assessment_items),
            has_workflow=bool(postflight_workflow_items),
            has_triage=bool(triage_items),
            has_review_postflight=bool(postflight_review_items),
            has_execution=bool(anchored_execution_items or explicit_queue_items),
            fresh_boundary=fresh_boundary,
            prefer_scan=prefer_scan and bool(scan_items),
            has_reassessment_blockers=has_reassessment_blockers,
            has_promoted_execution=has_promoted_execution,
        )
    )


def _execution_items_for_phase(
    phase: str,
    *,
    explicit_queue_items: list[WorkQueueItem],
    initial_review_items: list[WorkQueueItem],
    scan_items: list[WorkQueueItem],
    postflight_assessment_items: list[WorkQueueItem],
    postflight_review_items: list[WorkQueueItem],
    postflight_workflow_items: list[WorkQueueItem],
    triage_items: list[WorkQueueItem],
    reassessment_blockers: list[WorkQueueItem] | None = None,
    queue_backed_items: list[WorkQueueItem] | None = None,
) -> list[WorkQueueItem]:
    """Return the execution list for the display phase.

    Work phases (initial review, assessment postflight, review postflight,
    execute) are queue-backed whenever the plan tracks a live queue:
    ``queue_backed_items`` is exactly the plan's live queue mapped to items, so
    every queued ID is served and no unqueued ID is served. Workflow/triage/
    scan transitions keep their plan-derived partitions — they are gates, not
    queue work.
    """
    from amussis.engine.plan_ops import (
        LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT,
        LIFECYCLE_PHASE_EXECUTE,
        LIFECYCLE_PHASE_REVIEW_INITIAL,
        LIFECYCLE_PHASE_REVIEW_POSTFLIGHT,
        LIFECYCLE_PHASE_SCAN,
        LIFECYCLE_PHASE_TRIAGE_POSTFLIGHT,
        LIFECYCLE_PHASE_WORKFLOW_POSTFLIGHT,
    )

    if phase == LIFECYCLE_PHASE_REVIEW_INITIAL:
        return _queue_backed_or(queue_backed_items, initial_review_items)
    if phase == LIFECYCLE_PHASE_EXECUTE:
        return explicit_queue_items
    if phase == LIFECYCLE_PHASE_SCAN:
        return _scan_phase_items(scan_items)
    if phase == LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT:
        return _queue_backed_or(queue_backed_items, postflight_assessment_items)
    if phase == LIFECYCLE_PHASE_REVIEW_POSTFLIGHT:
        return _review_postflight_items(
            postflight_assessment_items,
            reassessment_blockers,
            queue_backed_items,
            postflight_review_items,
        )
    if phase == LIFECYCLE_PHASE_WORKFLOW_POSTFLIGHT:
        return postflight_workflow_items
    if phase == LIFECYCLE_PHASE_TRIAGE_POSTFLIGHT:
        return triage_items
    return []


def _build_backlog(
    p: _Partitions,
    execution_ids: set[str],
) -> list[WorkQueueItem]:
    backlog: list[WorkQueueItem] = []
    seen_ids = set(execution_ids)
    for item in (
        *p.objective_items,
        *p.initial_review_items,
        *p.postflight_assessment_items,
        *p.review_issue_items,
        *p.scan_items,
        *p.postflight_workflow_items,
        *p.triage_items,
    ):
        item_id = item.get("id", "")
        if item_id and item_id in seen_ids:
            continue
        if item_id:
            seen_ids.add(item_id)
        backlog.append(item)
    return backlog


def _resolve_snapshot_phase(
    effective_plan: PlanModel | None,
    *,
    fresh_boundary: bool,
    state: StateModel,
    p: _Partitions,
    inputs: _PhaseInputs,
) -> str:
    return _phase_for_snapshot(
        effective_plan,
        fresh_boundary=fresh_boundary,
        initial_review_items=inputs.initial_review_items,
        anchored_execution_items=p.anchored_execution_items,
        explicit_queue_items=p.explicit_queue_items,
        scan_items=p.scan_items,
        postflight_assessment_items=inputs.postflight_assessment_items,
        postflight_review_items=inputs.postflight_review_items,
        postflight_workflow_items=p.postflight_workflow_items,
        triage_items=p.triage_items,
        reassessment_blockers=p.reassessment_blockers,
        subjective_suppressed=subjective_synthesis_suppressed(state),
    )


def _resolve_execution_items(
    phase: str, p: _Partitions, inputs: _PhaseInputs
) -> list[WorkQueueItem]:
    return _execution_items_for_phase(
        phase,
        explicit_queue_items=p.explicit_queue_items,
        initial_review_items=inputs.initial_review_items,
        scan_items=p.scan_items,
        postflight_assessment_items=inputs.postflight_assessment_items,
        postflight_review_items=inputs.postflight_review_items,
        postflight_workflow_items=p.postflight_workflow_items,
        triage_items=p.triage_items,
        reassessment_blockers=p.reassessment_blockers,
        queue_backed_items=inputs.queue_backed_items,
    )


def _assemble_queue_snapshot(
    p: _Partitions,
    *,
    phase: str,
    execution_items: list[WorkQueueItem],
    effective_plan: PlanModel | None,
) -> QueueSnapshot:
    execution_ids = {item.get("id", "") for item in execution_items}
    backlog_items = _build_backlog(p, execution_ids)
    objective_backlog_count = _objective_backlog_count(
        p.objective_items, execution_ids
    )
    return QueueSnapshot(
        phase=phase,
        all_objective_items=tuple(p.objective_items),
        all_initial_review_items=tuple(p.initial_review_items),
        all_postflight_assessment_items=tuple(p.postflight_assessment_items),
        all_postflight_review_items=tuple(p.postflight_review_items),
        all_scan_items=tuple(p.scan_items),
        all_postflight_workflow_items=tuple(p.postflight_workflow_items),
        all_postflight_triage_items=tuple(p.triage_items),
        execution_items=tuple(execution_items),
        backlog_items=tuple(backlog_items),
        objective_in_scope_count=len(p.objective_items),
        planned_objective_count=len(p.explicit_objective_items),
        objective_execution_count=_objective_execution_count(execution_items),
        objective_backlog_count=objective_backlog_count,
        subjective_initial_count=len(p.initial_review_items),
        assessment_postflight_count=len(p.postflight_assessment_items),
        subjective_postflight_count=len(p.subjective_postflight_items),
        workflow_postflight_count=len(p.postflight_workflow_items),
        triage_pending_count=len(p.triage_items),
        has_unplanned_objective_blockers=len(p.explicit_objective_items)
        < len(p.objective_items),
        plan_tracks_work=bool(_live_planned_queue_ids(effective_plan)),
    )


def build_queue_snapshot(
    state: StateModel,
    *,
    options: object | None = None,
    plan: dict | None = None,
    target_strict: float = DEFAULT_TARGET_STRICT_SCORE,
    scan_path: object = _UNSET,
    scope: object = _UNSET,
    chronic: object = _UNSET,
) -> QueueSnapshot:
    """Build the canonical queue snapshot for the current state.

    ``scan_path`` / ``scope`` / ``chronic`` explicitly pin the partition
    inputs when given; unset, they are read from *options* as before. The
    keyword seam lets ``queue_context`` build a snapshot whose inputs match
    the queue options it will serve, so one snapshot can be threaded through
    every consumer of a single invocation.
    """
    context = _option_value(options, "context", None)
    effective_plan = _resolve_effective_plan(options, plan, context)
    effective_scan_path = _resolve_effective_scan_path(state, options, scan_path)
    p = _build_item_partitions(
        state,
        effective_plan=effective_plan,
        scan_path=cast(str | None, effective_scan_path),
        scope=cast(
            str | None,
            _resolve_option_value(options, scope, "scope", None),
        ),
        chronic=bool(_resolve_option_value(options, chronic, "chronic", False)),
        target_strict=target_strict,
    )
    fresh_boundary = _fresh_boundary_with_plan(effective_plan, p.initial_review_items)
    inputs = _phase_inputs_for_plan(p, effective_plan)
    phase = _resolve_snapshot_phase(
        effective_plan,
        fresh_boundary=fresh_boundary,
        state=state,
        p=p,
        inputs=inputs,
    )
    execution_items = _resolve_execution_items(phase, p, inputs)
    return _assemble_queue_snapshot(
        p,
        phase=phase,
        execution_items=execution_items,
        effective_plan=effective_plan,
    )


__all__ = [
    "QueueSnapshot",
    "build_queue_snapshot",
]
