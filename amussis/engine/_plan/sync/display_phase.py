"""Display-phase signal assembly for boundary-triggered plan reconciliation.

``pipeline._resolve_reconcile_display_phase`` delegates here so the phase
signal assembly stays equivalent to ``snapshot._derive_display_phase`` while
the reconcile pipeline itself stays focused on its ordered mutation steps.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.config import DEFAULT_TARGET_STRICT_SCORE
from amussis.base.enums import Status
from amussis.engine.contracts.issues import is_assessment_request, is_defect_work_item
from amussis.engine.contracts.plan_types import PlanModel
from amussis.engine.contracts.state_reads import (
    scan_path_of,
    subjective_synthesis_suppressed,
    work_items_of,
)
from amussis.engine.contracts.state_types import StateModel
from amussis.engine.state_api import path_scoped_issues
from amussis.engine._plan.lifecycle import LifecycleSignals, derive_display_phase
from amussis.engine._plan.operations.promoted_ids import has_promoted_execution_candidate
from amussis.engine._plan.policy.stale import triage_open_review_ids
from amussis.engine._plan.policy.subjective import compute_subjective_visibility
from amussis.engine._plan.schema import live_planned_queue_ids
from amussis.engine._plan.schema.constants import (
    PRE_REVIEW_WORKFLOW_IDS,
    WORKFLOW_COMMUNICATE_SCORE_ID,
    WORKFLOW_CREATE_PLAN_ID,
    WORKFLOW_DEFERRED_DISPOSITION_ID,
    WORKFLOW_RUN_SCAN_ID,
    WORKFLOW_SCORE_CHECKPOINT_ID,
)
from amussis.engine._plan.sync.pipeline_result import ReconcileResult
from amussis.engine._plan.triage.snapshot import TriageSnapshot, build_triage_snapshot

_SCAN_PHASE_WORKFLOW_IDS = {WORKFLOW_DEFERRED_DISPOSITION_ID, WORKFLOW_RUN_SCAN_ID}
_POSTFLIGHT_WORKFLOW_IDS = (PRE_REVIEW_WORKFLOW_IDS - _SCAN_PHASE_WORKFLOW_IDS) | {
    WORKFLOW_SCORE_CHECKPOINT_ID,
    WORKFLOW_COMMUNICATE_SCORE_ID,
    WORKFLOW_CREATE_PLAN_ID,
}


def _queue_order(plan: PlanModel) -> list[str]:
    return [
        item
        for item in coerce_sequence(plan["queue_order"])
        if isinstance(item, str) and item
    ]


def _fresh_boundary_from_scores(plan: PlanModel) -> bool:
    plan_start_scores = plan["plan_start_scores"]
    return not plan_start_scores or (
        isinstance(plan_start_scores, dict) and bool(plan_start_scores.get("reset"))
    )


def _resolve_policy(
    state: StateModel,
    plan: PlanModel,
    policy: object | None,
    *,
    target_strict: float,
) -> object:
    if policy is not None:
        return policy
    return compute_subjective_visibility(
        state, target_strict=target_strict, plan=plan
    )


def _scoped_subjective_issues(state: StateModel) -> Mapping[str, Any]:
    return path_scoped_issues(
        work_items_of(state) or coerce_mapping(state.get("issues")),
        scan_path_of(state),
    )


def _initial_review_signal(
    state: StateModel,
    plan: PlanModel,
    subjective_issues: Mapping[str, Any],
    *,
    target_strict: float,
) -> bool:
    from amussis.engine.work_queue import build_subjective_items

    return any(
        item.get("initial_review")
        for item in build_subjective_items(
            state, subjective_issues, threshold=target_strict, plan=plan
        )
    )


def _has_policy_backlog(policy: object) -> bool:
    return bool(
        set(getattr(policy, "stale_ids", ()) or ())
        | set(getattr(policy, "under_target_ids", ()) or ())
    )


def _has_open_assessment_request(subjective_issues: Mapping[str, Any]) -> bool:
    return any(
        is_assessment_request(issue)
        for issue in subjective_issues.values()
        if isinstance(issue, dict)
        and issue.get("status") in (None, Status.OPEN)
    )


def _workflow_signals(
    order: Sequence[str], result: ReconcileResult
) -> tuple[bool, bool]:
    prefer_scan = any(item in _SCAN_PHASE_WORKFLOW_IDS for item in order)
    has_workflow = bool(result.workflow_injected_ids) or any(
        item in _POSTFLIGHT_WORKFLOW_IDS for item in order
    )
    return prefer_scan, has_workflow


def _has_triage_signal(order: Sequence[str], result: ReconcileResult) -> bool:
    return bool(
        (result.triage and (result.triage.injected or result.triage.deferred))
        or any(item.startswith("triage::") for item in order)
    )


def _triage_completed_current(triage_snapshot: TriageSnapshot) -> bool:
    return (
        triage_snapshot.triage_has_run
        and not triage_snapshot.has_triage_in_queue
        and not triage_snapshot.is_triage_stale
    )


def _triage_gated_review(triage_snapshot: TriageSnapshot) -> bool:
    return _triage_completed_current(triage_snapshot) and bool(
        triage_snapshot.live_open_ids
    )


def _is_open_defect_issue(issue: object) -> bool:
    return (
        isinstance(issue, dict)
        and issue.get("status") == Status.OPEN
        and not is_assessment_request(issue)
    )


def _execution_candidates(
    order: Sequence[str], skipped: Mapping[str, Any]
) -> set[str]:
    return {
        item
        for item in order
        if not item.startswith(("subjective::", "workflow::", "triage::"))
        and item not in skipped
    }


def _promoted_execution_ids(
    order: Sequence[str],
    plan: PlanModel,
    state: StateModel,
) -> set[str]:
    skipped = coerce_mapping(plan["skipped"])
    execution_ids = _execution_candidates(order, skipped)
    issues = work_items_of(state) or coerce_mapping(state.get("issues"))
    return {
        issue_id
        for issue_id in execution_ids
        if _is_open_defect_issue(issues.get(issue_id))
    }


def _has_real_work(state: StateModel, plan: PlanModel, *, suppressed: bool) -> bool:
    from amussis.engine.work_queue import served_queued_items

    has_real_work = any(
        not is_assessment_request(item)
        for item in served_queued_items(state, plan)
    )
    if suppressed and not has_real_work:
        from amussis.engine.work_queue import has_executable_objective_work

        has_real_work = has_executable_objective_work(state, plan)
    return has_real_work


def _has_review_postflight(
    plan: PlanModel,
    state: StateModel,
    *,
    triage_gated_review: bool,
    has_real_work: bool,
) -> bool:
    return triage_gated_review or (
        not has_real_work and bool(triage_open_review_ids(plan, state))
    )


def _has_postflight_assessment(
    policy: object,
    subjective_issues: Mapping[str, Any],
    *,
    has_initial_review: bool,
    suppressed: bool,
) -> bool:
    return (
        (_has_policy_backlog(policy) or _has_open_assessment_request(subjective_issues))
        and not has_initial_review
        and not suppressed
    )


def _suppressed_real_work(suppressed: bool, has_real_work: bool) -> bool:
    return suppressed and has_real_work


def _clear_competing_lanes(
    preserve_triaged_execution: bool, suppressed_real_work: bool
) -> bool:
    return preserve_triaged_execution or suppressed_real_work


def _has_ready_reassessment_blockers(
    plan: PlanModel,
    state: StateModel,
    triage_snapshot: TriageSnapshot,
) -> bool:
    triage_meta = coerce_mapping(plan["epic_triage_meta"])
    if not triage_meta.get("last_completed_at"):
        return False
    if not _triage_completed_current(triage_snapshot):
        return False
    # Deferred through the public queue facade: importing the queue
    # package at call time keeps the sync -> queue edge out of the module graph.
    from amussis.engine.work_queue import (
        build_issue_items,
        review_blockers,
        scored_dimensions,
    )

    items = build_issue_items(
        state,
        scan_path=scan_path_of(state),
        status_filter="open",
        scope=None,
        chronic=False,
        forced_ids=live_planned_queue_ids(plan),
    )
    ready_blockers = review_blockers(
        (item for item in items if is_defect_work_item(item)),
        blocking_dims=scored_dimensions(state),
    )
    return bool(ready_blockers)


class _DisplayBaseLanes(NamedTuple):
    order: list[str]
    fresh_boundary: bool
    suppressed: bool
    has_initial_review: bool
    has_postflight_assessment: bool
    prefer_scan: bool
    has_workflow: bool
    has_triage: bool


def _base_display_lanes(
    plan: PlanModel,
    state: StateModel,
    *,
    result: ReconcileResult,
    policy: object | None,
    target_strict: float,
) -> _DisplayBaseLanes:
    order = _queue_order(plan)
    fresh_boundary = _fresh_boundary_from_scores(plan)
    policy = _resolve_policy(state, plan, policy, target_strict=target_strict)
    # Objective/CI suppresses subjective lanes outright.
    suppressed = subjective_synthesis_suppressed(state)
    # Initial review is the snapshot's initial lane: split shared-builder
    # items by ``initial_review`` as the snapshot does (file "." in scope).
    # Persisted requests likewise serve the postflight lane below.
    subjective_issues = _scoped_subjective_issues(state)
    has_initial_review = _initial_review_signal(
        state, plan, subjective_issues, target_strict=target_strict
    )
    fresh_boundary = fresh_boundary or has_initial_review
    has_postflight_assessment = _has_postflight_assessment(
        policy,
        subjective_issues,
        has_initial_review=has_initial_review,
        suppressed=suppressed,
    )
    prefer_scan, has_workflow = _workflow_signals(order, result)
    has_triage = _has_triage_signal(order, result)
    return _DisplayBaseLanes(
        order=order,
        fresh_boundary=fresh_boundary,
        suppressed=suppressed,
        has_initial_review=has_initial_review,
        has_postflight_assessment=has_postflight_assessment,
        prefer_scan=prefer_scan,
        has_workflow=has_workflow,
        has_triage=has_triage,
    )


def resolve_reconcile_display_phase(
    plan: PlanModel,
    state: StateModel,
    *,
    result: ReconcileResult,
    policy: object | None,
    preserve_triaged_execution: bool = False,
    target_strict: float = DEFAULT_TARGET_STRICT_SCORE,
) -> str:
    """Derive the display phase from queue contents.

    Returns a SHORT display name (review, assessment, workflow, triage,
    execute, scan) — never a persisted mode.

    Keep this equivalent to ``snapshot._derive_display_phase`` for materialized
    plan states. See ``test_phase_derivation_equivalence_matrix``.
    """
    lanes = _base_display_lanes(
        plan,
        state,
        result=result,
        policy=policy,
        target_strict=target_strict,
    )
    triage_snapshot = build_triage_snapshot(plan, state)
    triage_gated_review = _triage_gated_review(triage_snapshot)
    # Queue membership alone is not execution work: a queued id the
    # snapshot universe cannot serve (closed, suppressed, zone-skipped,
    # or outside the scan path) must not hold the persisted phase in
    # execute while the snapshot derives scan. Assessment requests are
    # review-lane work, never execute-lane work.
    promoted_execution_ids = _promoted_execution_ids(lanes.order, plan, state)
    has_real_work = _has_real_work(state, plan, suppressed=lanes.suppressed)
    has_review_postflight = _has_review_postflight(
        plan,
        state,
        triage_gated_review=triage_gated_review,
        has_real_work=has_real_work,
    )
    prefer_scan = lanes.prefer_scan
    has_initial_review = lanes.has_initial_review
    has_postflight_assessment = lanes.has_postflight_assessment
    has_workflow = lanes.has_workflow
    has_triage = lanes.has_triage
    suppressed_real_work = _suppressed_real_work(lanes.suppressed, has_real_work)
    if _clear_competing_lanes(preserve_triaged_execution, suppressed_real_work):
        prefer_scan = False
        has_initial_review = False
        has_postflight_assessment = False
        has_workflow = False
        has_triage = False
        has_review_postflight = False
    has_reassessment_blockers = _has_ready_reassessment_blockers(
        plan, state, triage_snapshot
    ) and not suppressed_real_work
    return derive_display_phase(
        LifecycleSignals(
            has_initial_review=has_initial_review,
            has_postflight_assessment=has_postflight_assessment,
            has_workflow=has_workflow,
            has_triage=has_triage,
            has_review_postflight=has_review_postflight,
            has_execution=has_real_work,
            fresh_boundary=lanes.fresh_boundary,
            prefer_scan=prefer_scan,
            has_reassessment_blockers=has_reassessment_blockers,
            has_promoted_execution=has_promoted_execution_candidate(
                plan,
                promoted_execution_ids,
            ),
        )
    )


__all__ = ["resolve_reconcile_display_phase"]
