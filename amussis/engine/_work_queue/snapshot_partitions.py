"""Item and partition derivation for the canonical queue snapshot.

Split from ``amussis.engine._work_queue.snapshot``, which stays the facade.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, NamedTuple

from amussis.engine.plan_state import SUBJECTIVE_PREFIX, PlanModel
from amussis.engine.plan_state import executable_objective_ids as _executable_objective_ids
from amussis.engine.plan_state import live_planned_queue_ids as _live_planned_queue_ids

if TYPE_CHECKING:
    from amussis.state_io import StateModel

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.engine._state.filtering import path_scoped_issues
from amussis.engine.contracts.issues import (
    counts_toward_objective_backlog, is_assessment_request, is_review_work_item,
    suppressed_issue_ids,
)
from amussis.engine._work_queue.execution_merge import (
    _executable_review_issue_items, _review_board_active,
)
from amussis.engine._work_queue.ranking import build_issue_items
from amussis.engine._work_queue.snapshot_partitions_helpers import (
    merge_execution_partition as _merge_execution_partition,
    postflight_review_and_assessment as _postflight_review_and_assessment,
    reassessment_blockers as _reassessment_blockers,
)
from amussis.engine.state_api import executable_blocker_ids
from amussis.engine.contracts.state_reads import (
    scan_path_of,
    subjective_synthesis_suppressed,
    work_items_of,
)
from amussis.engine.scan_path_option import _ScanPathFromState
from amussis.engine._work_queue.synthetic import (
    build_subjective_items, build_triage_stage_items,
)
from amussis.engine._work_queue.synthetic_workflow import (
    build_communicate_score_item, build_create_plan_item,
    build_deferred_disposition_item, build_import_scores_item,
    build_run_scan_item, build_score_checkpoint_item,
)
from amussis.engine._work_queue.types import WorkQueueItem
from amussis.engine.plan_triage import protected_review_issue_ids

def _option_value(options: object | None, name: str, default: Any) -> Any:
    if options is None:
        return default
    return getattr(options, name, default)


def _resolved_scan_path(options: object | None, state: StateModel) -> str | None:
    scan_path = _option_value(options, "scan_path", scan_path_of(state))
    if isinstance(scan_path, _ScanPathFromState):
        return scan_path_of(state)
    return scan_path


def _is_fresh_boundary(plan: PlanModel | None) -> bool:
    if not isinstance(plan, dict):
        return True
    scores = plan.get("plan_start_scores")
    if not scores:
        return True
    return isinstance(scores, dict) and bool(scores.get("reset"))


def _is_objective_item(item: WorkQueueItem, *, skipped_ids: set[str]) -> bool:
    return (
        item.get("kind") in {"issue", "cluster"}
        and counts_toward_objective_backlog(item)
        and item.get("id", "") not in skipped_ids
    )


def _review_issue_items(
    items: Iterable[WorkQueueItem],
    plan: PlanModel | None = None,
) -> list[WorkQueueItem]:
    """Return review findings visible to automation and queue views.

    Protected IDs stay open in state but absent from the automated queue.
    """
    protected_ids = protected_review_issue_ids(plan)
    return [
        item
        for item in items
        if is_review_work_item(item) and item.get("id", "") not in protected_ids
    ]


def _assessment_request_items(items: Iterable[WorkQueueItem]) -> list[WorkQueueItem]:
    return [item for item in items if is_assessment_request(item)]


def _all_cluster_issue_ids(plan: PlanModel | None) -> set[str]:
    """Return issue IDs owned by any cluster (regardless of status)."""
    if not isinstance(plan, dict):
        return set()
    all_ids: set[str] = set()
    for cluster in coerce_mapping(plan.get("clusters")).values():
        if not isinstance(cluster, dict):
            continue
        for issue_id in coerce_sequence(cluster.get("issue_ids")):
            if isinstance(issue_id, str) and issue_id:
                all_ids.add(issue_id)
    return all_ids


def _queued_work_ids(plan: PlanModel | None) -> set[str]:
    """Return live ``queue_order`` entries.

    Retired ``subjective::*`` mirrors are excluded so they never serve work.
    """
    if not isinstance(plan, dict):
        return set()
    skipped_ids = set(coerce_mapping(plan.get("skipped")).keys())
    return {
        str(issue_id)
        for issue_id in coerce_sequence(plan.get("queue_order"))
        if isinstance(issue_id, str)
        and issue_id
        and issue_id not in skipped_ids
        and not issue_id.startswith(SUBJECTIVE_PREFIX)
    }


def _objective_ids(items: list[WorkQueueItem], skipped_ids: set[str]) -> set[str]:
    return {
        str(item.get("id", ""))
        for item in items
        if _is_objective_item(item, skipped_ids=skipped_ids)
    }


def _executable_review_ids(
    plan: PlanModel | None,
    state: StateModel,
    items: list[WorkQueueItem],
) -> set[str]:
    return {
        str(item.get("id", ""))
        for item in _executable_review_issue_items(
            plan, state, _review_issue_items(items, plan)
        )
    }


def _triaged_ids(plan: PlanModel | None) -> set[str]:
    return set(
        coerce_mapping((plan or {}).get("epic_triage_meta")).get(
            "triaged_ids", []
        )
        or []
    )


def _gate_executable_objectives(
    executable_ids: set[str],
    plan: PlanModel | None,
    state: StateModel,
    executable_review_ids: set[str],
) -> set[str]:
    if _review_board_active(plan, state, executable_review_ids):
        # Mirror the snapshot merge: an active board serves only board
        # review findings and triaged objectives.
        executable_ids &= _triaged_ids(plan) | executable_review_ids
    if isinstance(plan, dict) and not _live_planned_queue_ids(plan):
        executable_ids -= _all_cluster_issue_ids(plan)
    return executable_ids


def has_executable_objective_work(
    state: StateModel, plan: PlanModel | None
) -> bool:
    """Whether *state* holds mechanical work the snapshot would serve.

    Reuses ``build_issue_items`` (zone/confidence eligibility) plus the
    objective partition and review-board gate at default scope/chronic.
    """
    skipped_ids = set(coerce_mapping((plan or {}).get("skipped")).keys())
    items = build_issue_items(
        state,
        scan_path=scan_path_of(state),
        status_filter="open",
        scope=None,
        chronic=False,
        forced_ids=_live_planned_queue_ids(plan),
    )
    scoped_issues = path_scoped_issues(
        work_items_of(state) or coerce_mapping(state.get("issues")),
        scan_path_of(state),
    )
    suppressed_ids = suppressed_issue_ids(scoped_issues)
    blocker_ids = executable_blocker_ids(scoped_issues)
    executable_ids = _executable_objective_ids(
        _objective_ids(items, skipped_ids),
        plan,
        suppressed_ids=suppressed_ids,
        always_executable_ids=blocker_ids,
    )
    executable_review_ids = _executable_review_ids(plan, state, items)
    executable_ids = _gate_executable_objectives(
        executable_ids, plan, state, executable_review_ids
    )
    return bool(executable_ids)


def served_queued_items(
    state: StateModel, plan: PlanModel | None
) -> list[WorkQueueItem]:
    """Live queued items present in the snapshot's servable universe.

    Same input the snapshot partitions build from: open items at the
    state's scan path with the live queue forced. Queued ids whose
    records are closed, suppressed, zone-skipped, or outside the scan
    path are absent, as are persisted assessment requests under a
    suppressing profile (presentation-only there). Membership alone
    does not mean the snapshot's execute lane serves the item; callers
    that need execution specifically filter assessment requests out.
    """
    queued_ids = _live_planned_queue_ids(plan)
    if not queued_ids:
        return []
    suppressed = subjective_synthesis_suppressed(state)
    return [
        item
        for item in build_issue_items(
            state,
            scan_path=scan_path_of(state),
            status_filter="open",
            scope=None,
            chronic=False,
            forced_ids=queued_ids,
        )
        if str(item.get("id", "")) in queued_ids
        and not (suppressed and is_assessment_request(item))
    ]


def queue_boundary_ready(
    state: StateModel,
    plan: PlanModel | None,
    *,
    other_state_ids: set[str] | None = None,
    has_unreadable_sibling: bool = False,
) -> bool:
    """Whether no served work remains in the live queue (cycle boundary).

    A queued id absent from *state* may be live work owned by a sibling
    language state: it stays substantive when named in
    ``other_state_ids`` or when a sibling state is unreadable (fail
    closed). Ids present in *state* but unserved (closed, suppressed,
    out of scope) never hold the boundary.
    """
    if served_queued_items(state, plan):
        return False
    queued_ids = _live_planned_queue_ids(plan)
    if not queued_ids:
        return True
    present_ids = set(
        (
            coerce_mapping(state.get("work_items"))
            or coerce_mapping(state.get("issues"))
        ).keys()
    )
    foreign_ids = other_state_ids or set()
    return not any(
        issue_id not in present_ids
        and (issue_id in foreign_ids or has_unreadable_sibling)
        for issue_id in queued_ids
    )


def _subjective_partitions(
    state: StateModel,
    *,
    scoped_issues: dict[str, dict],
    threshold: float,
    plan: PlanModel | None,
) -> tuple[list[WorkQueueItem], list[WorkQueueItem]]:
    """Split canonical assessment requests into initial/postflight lanes."""
    candidates = build_subjective_items(
        state, scoped_issues, threshold=threshold, plan=plan)
    initial = [item for item in candidates if item.get("initial_review")]
    postflight = [item for item in candidates if not item.get("initial_review")]
    return initial, postflight


def _workflow_partitions(
    plan: PlanModel | None,
    state: StateModel,
) -> tuple[list[WorkQueueItem], list[WorkQueueItem], list[WorkQueueItem]]:
    if not isinstance(plan, dict):
        return [], [], []
    scan_items: list[WorkQueueItem] = [
        item for item in (build_deferred_disposition_item(plan), build_run_scan_item(plan))
        if item is not None
    ]
    postflight_workflow: list[WorkQueueItem] = [
        item for item in (
            build_score_checkpoint_item(plan, state), build_import_scores_item(plan, state),
            build_communicate_score_item(plan, state), build_create_plan_item(plan, state),
        ) if item is not None
    ]
    triage_items = build_triage_stage_items(plan, state)
    return scan_items, postflight_workflow, triage_items


class _Partitions(NamedTuple):
    """All item lists computed from state + plan, before phase resolution."""

    objective_items: list[WorkQueueItem]
    explicit_objective_items: list[WorkQueueItem]
    review_issue_items: list[WorkQueueItem]
    initial_review_items: list[WorkQueueItem]
    subjective_postflight_items: list[WorkQueueItem]
    postflight_assessment_items: list[WorkQueueItem]
    postflight_review_items: list[WorkQueueItem]
    reassessment_blockers: list[WorkQueueItem]
    scan_items: list[WorkQueueItem]
    postflight_workflow_items: list[WorkQueueItem]
    triage_items: list[WorkQueueItem]
    explicit_queue_items: list[WorkQueueItem]
    anchored_execution_items: list[WorkQueueItem]


def _scoped_issue_state(
    state: StateModel,
    scan_path: str | None,
) -> tuple[dict[str, dict], set[str], set[str]]:
    scoped_issues = path_scoped_issues(
        (coerce_mapping(state.get("work_items")) or coerce_mapping(state.get("issues"))),
        scan_path,
    )
    suppressed_ids = suppressed_issue_ids(scoped_issues)
    blocker_ids = executable_blocker_ids(scoped_issues)
    return scoped_issues, suppressed_ids, blocker_ids


def _objective_partition(
    items: list[WorkQueueItem],
    plan: PlanModel | None,
    *,
    skipped_ids: set[str],
    suppressed_ids: set[str],
    blocker_ids: set[str],
) -> tuple[list[WorkQueueItem], list[WorkQueueItem]]:
    objective_items = [
        item
        for item in items
        if _is_objective_item(item, skipped_ids=skipped_ids)
    ]
    executable_objective_ids = _executable_objective_ids(
        {item.get("id", "") for item in objective_items},
        plan,
        suppressed_ids=suppressed_ids,
        always_executable_ids=blocker_ids,
    )
    all_clustered_ids = _all_cluster_issue_ids(plan)
    if (
        isinstance(plan, dict)
        and not _live_planned_queue_ids(plan)
        and all_clustered_ids & executable_objective_ids
    ):
        executable_objective_ids -= all_clustered_ids
    explicit_objective_items = [
        item for item in objective_items
        if item.get("id", "") in executable_objective_ids
    ]
    return objective_items, explicit_objective_items


class _IssueSelection(NamedTuple):
    """Issue-selection filters forwarded from the snapshot options."""

    scan_path: str | None
    scope: str | None
    chronic: bool


def _issue_partition_inputs(
    state: StateModel,
    effective_plan: PlanModel | None,
    selection: _IssueSelection,
) -> tuple[
    list[WorkQueueItem], dict[str, dict], list[WorkQueueItem], list[WorkQueueItem]
]:
    skipped_ids = set(coerce_mapping((effective_plan or {}).get("skipped")).keys())
    scoped_issues, suppressed_ids, blocker_ids = _scoped_issue_state(
        state, selection.scan_path
    )
    all_issue_items = build_issue_items(
        state,
        scan_path=selection.scan_path,
        status_filter="open",
        scope=selection.scope,
        chronic=selection.chronic,
        forced_ids=_live_planned_queue_ids(effective_plan),
    )
    objective_items, explicit_objective_items = _objective_partition(
        all_issue_items,
        effective_plan,
        skipped_ids=skipped_ids,
        suppressed_ids=suppressed_ids,
        blocker_ids=blocker_ids,
    )
    return all_issue_items, scoped_issues, objective_items, explicit_objective_items


def _build_item_partitions(
    state: StateModel,
    *,
    effective_plan: PlanModel | None,
    scan_path: str | None,
    scope: str | None,
    chronic: bool,
    target_strict: float,
) -> _Partitions:
    """Build all item partitions from state and plan."""
    inputs = _issue_partition_inputs(
        state,
        effective_plan,
        _IssueSelection(scan_path=scan_path, scope=scope, chronic=chronic),
    )
    (all_issue_items, scoped_issues, objective_items,
     explicit_objective_items) = inputs
    review_issue_items = _review_issue_items(all_issue_items, effective_plan)
    assessment_request_items = _assessment_request_items(all_issue_items)
    executable_review_items = _executable_review_issue_items(
        effective_plan, state, review_issue_items
    )
    (initial_review_items, subjective_postflight_items) = _subjective_partitions(
        state, scoped_issues=scoped_issues,
        threshold=target_strict, plan=effective_plan,
    )
    explicit_queue_items, anchored_execution_items = _merge_execution_partition(
        all_issue_items, explicit_objective_items, effective_plan, state,
        review_issue_items, assessment_request_items, executable_review_items,
    )
    (postflight_assessment, postflight_review_items) = (
        _postflight_review_and_assessment(
            state, effective_plan,
            subjective_postflight_items=subjective_postflight_items,
            assessment_request_items=assessment_request_items,
            executable_review_items=executable_review_items,
            objective_items=objective_items,
        )
    )
    scan_items, postflight_workflow_items, triage_items = _workflow_partitions(
        effective_plan, state
    )
    reassessment_blockers = _reassessment_blockers(
        effective_plan, state, postflight_review_items
    )
    return _Partitions(
        objective_items=objective_items,
        explicit_objective_items=explicit_objective_items,
        review_issue_items=review_issue_items,
        initial_review_items=initial_review_items,
        subjective_postflight_items=subjective_postflight_items,
        postflight_assessment_items=postflight_assessment,
        postflight_review_items=postflight_review_items,
        reassessment_blockers=reassessment_blockers,
        scan_items=scan_items,
        postflight_workflow_items=postflight_workflow_items,
        triage_items=triage_items,
        explicit_queue_items=explicit_queue_items,
        anchored_execution_items=anchored_execution_items,
    )
