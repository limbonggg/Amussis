"""Canonical queue snapshot for phase and visibility decisions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import cast

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.config import DEFAULT_TARGET_STRICT_SCORE
from amussis.engine._plan.lifecycle import LifecycleSignals, derive_display_phase
from amussis.engine.contracts.issues import counts_toward_objective_backlog
from amussis.engine.contracts.state_reads import (
    scan_path_of,
    subjective_synthesis_suppressed,
)
from amussis.engine.contracts.state_types import StateModel
from amussis.engine.scan_path_option import _ScanPathFromState
from amussis.engine._work_queue.snapshot_partitions import (
    _build_item_partitions,
    _is_fresh_boundary,
    _option_value,
    _Partitions,
    _queued_work_ids,
)
from amussis.engine._work_queue.types import WorkQueueItem
from amussis.engine.plan_state import (
    PlanModel,
    WORKFLOW_DEFERRED_DISPOSITION_ID,
    WORKFLOW_RUN_SCAN_ID,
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
    from amussis.engine.plan_ops import (
        current_lifecycle_phase,
        has_promoted_execution_candidate,
    )

    has_execution = bool(anchored_execution_items or explicit_queue_items)
    execution_ids = {
        str(item.get("id", ""))
        for item in (*anchored_execution_items, *explicit_queue_items)
        if item.get("id")
    }
    raw_phase = None
    if isinstance(plan, dict):
        plan_model: PlanModel = cast(PlanModel, plan)
        raw_phase = current_lifecycle_phase(plan_model)
    persisted_phase = None
    if isinstance(plan, dict) and isinstance(plan.get("refresh_state"), dict):
        persisted_phase = plan["refresh_state"].get("lifecycle_phase")
    if subjective_suppressed:
        # Subjective lanes never outrank mechanical work under an
        # objective/CI profile, whatever phase was persisted before.
        initial_review_items = []
        postflight_assessment_items = []
    suppress_postflight_signals = has_execution and (
        subjective_suppressed
        or persisted_phase == "execute"
        or raw_phase == "execute"
        or raw_phase is None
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
        return queue_backed_items if queue_backed_items is not None else initial_review_items
    if phase == LIFECYCLE_PHASE_EXECUTE:
        return explicit_queue_items
    if phase == LIFECYCLE_PHASE_SCAN:
        deferred_items = [
            item
            for item in scan_items
            if item.get("id") == WORKFLOW_DEFERRED_DISPOSITION_ID
        ]
        if deferred_items:
            return deferred_items
        return [item for item in scan_items if item.get("id") == WORKFLOW_RUN_SCAN_ID]
    if phase == LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT:
        return (
            queue_backed_items
            if queue_backed_items is not None
            else postflight_assessment_items
        )
    if phase == LIFECYCLE_PHASE_REVIEW_POSTFLIGHT:
        if postflight_assessment_items and reassessment_blockers:
            return reassessment_blockers
        return (
            queue_backed_items
            if queue_backed_items is not None
            else postflight_review_items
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


_UNSET = object()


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
    effective_plan = cast(
        "PlanModel | None",
        (
            context.plan
            if context is not None
            else (plan if plan is not None else _option_value(options, "plan", None))
        ),
    )
    effective_scan_path = (
        scan_path
        if scan_path is not _UNSET
        else _option_value(options, "scan_path", scan_path_of(state))
    )
    if isinstance(effective_scan_path, _ScanPathFromState):
        effective_scan_path = scan_path_of(state)

    p = _build_item_partitions(
        state,
        effective_plan=effective_plan,
        scan_path=cast(str | None, effective_scan_path),
        scope=cast(
            str | None,
            scope if scope is not _UNSET else _option_value(options, "scope", None),
        ),
        chronic=bool(
            chronic
            if chronic is not _UNSET
            else _option_value(options, "chronic", False)
        ),
        target_strict=target_strict,
    )

    fresh_boundary = _is_fresh_boundary(effective_plan)
    if effective_plan is not None:
        queue_order = coerce_sequence(effective_plan.get("queue_order"))
        skipped_ids = set(coerce_mapping(effective_plan.get("skipped")))
        queued_ids = {
            issue_id
            for issue_id in queue_order
            if isinstance(issue_id, str) and issue_id not in skipped_ids
        }
        fresh_boundary = fresh_boundary or any(
            item.get("id", "") in queued_ids for item in p.initial_review_items
        )
        fresh_boundary = fresh_boundary or bool(p.initial_review_items)

    queued_work_ids = _queued_work_ids(effective_plan)
    queue_backed_items: list[WorkQueueItem] | None = None
    phase_initial_review_items = p.initial_review_items
    phase_postflight_assessment_items = p.postflight_assessment_items
    phase_postflight_review_items = p.postflight_review_items
    if queued_work_ids:
        # Canonical assessment requests are owed work regardless of
        # queue_order membership (dimensions left the queue); they are
        # never gated by retired synthetic ids. Queue-backed lanes
        # serve them alongside explicit queue items.
        phase_postflight_review_items = [
            item
            for item in p.postflight_review_items
            if str(item.get("id", "")) not in queued_work_ids
            and not (
                item.get("kind") == "issue"
                and str(item.get("detector", "")) == "subjective_review"
            )
        ]
        queue_backed_items = list(p.explicit_queue_items)
        seen_backed_ids = {str(item.get("id", "")) for item in queue_backed_items}
        for item in (*p.initial_review_items, *p.postflight_assessment_items):
            item_id = str(item.get("id", ""))
            if item_id and item_id not in seen_backed_ids:
                seen_backed_ids.add(item_id)
                queue_backed_items.append(item)
        # Initial-review items lead their phase: they must sort ahead
        # of queue-ordered objectives, whose stamped plan positions
        # would otherwise win now that retired mirrors (which carried
        # those positions) are gone from queue_order. Postflight
        # assessment items keep plan order behind queued findings.
        _lane_ids = {
            str(item.get("id", "")) for item in p.initial_review_items
        }
        queue_backed_items.sort(
            key=lambda item: 0 if str(item.get("id", "")) in _lane_ids else 1
        )

    phase = _phase_for_snapshot(
        effective_plan,
        fresh_boundary=fresh_boundary,
        initial_review_items=phase_initial_review_items,
        anchored_execution_items=p.anchored_execution_items,
        explicit_queue_items=p.explicit_queue_items,
        scan_items=p.scan_items,
        postflight_assessment_items=phase_postflight_assessment_items,
        postflight_review_items=phase_postflight_review_items,
        postflight_workflow_items=p.postflight_workflow_items,
        triage_items=p.triage_items,
        reassessment_blockers=p.reassessment_blockers,
        subjective_suppressed=subjective_synthesis_suppressed(state),
    )
    execution_items = _execution_items_for_phase(
        phase,
        explicit_queue_items=p.explicit_queue_items,
        initial_review_items=phase_initial_review_items,
        scan_items=p.scan_items,
        postflight_assessment_items=phase_postflight_assessment_items,
        postflight_review_items=phase_postflight_review_items,
        postflight_workflow_items=p.postflight_workflow_items,
        triage_items=p.triage_items,
        reassessment_blockers=p.reassessment_blockers,
        queue_backed_items=queue_backed_items,
    )

    execution_ids = {item.get("id", "") for item in execution_items}
    backlog_items = _build_backlog(p, execution_ids)
    objective_backlog_count = sum(
        1 for item in p.objective_items if item.get("id", "") not in execution_ids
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
        objective_execution_count=sum(
            1
            for item in execution_items
            if item.get("kind") in {"issue", "cluster"}
            and counts_toward_objective_backlog(item)
        ),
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


__all__ = [
    "QueueSnapshot",
    "build_queue_snapshot",
]
