"""Shared boundary-triggered plan reconciliation pipeline."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Any, Literal, cast

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.enums import Status
from amussis.engine.contracts.state_reads import (
    scan_path_of,
    subjective_synthesis_suppressed,
    work_items_of,
)
from amussis.engine.contracts.state_types import StateModel
from amussis.engine._plan.operations.cluster.auto import auto_cluster_issues
from amussis.engine._plan.schema.constants import (
    PRE_REVIEW_WORKFLOW_IDS,
    WORKFLOW_COMMUNICATE_SCORE_ID,
    WORKFLOW_CREATE_PLAN_ID,
    WORKFLOW_DEFERRED_DISPOSITION_ID,
    WORKFLOW_RUN_SCAN_ID,
    WORKFLOW_SCORE_CHECKPOINT_ID,
    QueueSyncResult,
    is_synthetic_id,
)
from amussis.engine._plan.lifecycle import LifecycleSignals, derive_display_phase
from amussis.engine._plan.operations.meta import append_log_entry
from amussis.engine._plan.operations.queue import remove_queue_entries
from amussis.engine._plan.policy.stale import (
    id_kept_from_other_language,
    open_review_ids,
    triage_open_review_ids,
)
from amussis.engine._plan.operations.promoted_ids import has_promoted_execution_candidate
from amussis.engine._plan.policy.subjective import compute_subjective_visibility
from amussis.engine._plan.lifecycle.mode import (
    has_live_triaged_execution_board,
    user_facing_mode,
)
from amussis.engine._plan.lifecycle.refresh_markers import _set_lifecycle_phase
from amussis.engine.contracts.plan_types import PlanModel
from amussis.engine._plan.schema import live_planned_queue_ids
from amussis.engine._plan.sync.dimensions import sync_subjective_dimensions
from amussis.engine._plan.sync.phase_cleanup import prune_synthetic_for_phase
from amussis.engine._plan.sync.triage import sync_triage_needed
from amussis.engine._plan.sync.workflow import (
    sync_communicate_score_needed,
    sync_create_plan_needed,
)
from amussis.engine._plan.triage.protection import clear_protected_triage_artifacts
from amussis.engine._plan.triage.snapshot import build_triage_snapshot
from amussis.engine.contracts.issues import is_assessment_request
from amussis.engine.contracts.issues import is_defect_work_item
from amussis.state_scoring import ScoreSnapshot, measured_score_snapshot

_SCAN_PHASE_WORKFLOW_IDS = {WORKFLOW_DEFERRED_DISPOSITION_ID, WORKFLOW_RUN_SCAN_ID}
_POSTFLIGHT_WORKFLOW_IDS = (PRE_REVIEW_WORKFLOW_IDS - _SCAN_PHASE_WORKFLOW_IDS) | {
    WORKFLOW_SCORE_CHECKPOINT_ID, WORKFLOW_COMMUNICATE_SCORE_ID, WORKFLOW_CREATE_PLAN_ID
}


@dataclass
class ReconcileResult:
    """Mutation summary for one boundary-triggered reconcile pass."""

    subjective: QueueSyncResult | None = None
    auto_cluster_changes: int = 0
    communicate_score: QueueSyncResult | None = None
    create_plan: QueueSyncResult | None = None
    triage: QueueSyncResult | None = None
    lifecycle_phase: str = ""
    lifecycle_phase_changed: bool = False
    queue_entries_pruned: list[str] | None = None
    phase_cleanup_pruned: list[str] | None = None
    checkpoint_plan_start: dict | None = None
    checkpoint_prev_start: dict | None = None
    protected_triage_flipped: list[str] = field(default_factory=list)

    @property
    def dirty(self) -> bool:
        return any(
            (
                self.subjective is not None and bool(self.subjective.changes),
                self.auto_cluster_changes > 0,
                self.communicate_score is not None and bool(self.communicate_score.changes),
                self.create_plan is not None and bool(self.create_plan.changes),
                self.triage is not None
                and bool(
                    self.triage.changes or getattr(self.triage, "deferred", False)
                ),
                self.lifecycle_phase_changed,
                bool(self.queue_entries_pruned) or bool(self.phase_cleanup_pruned),
                bool(self.protected_triage_flipped),
            )
        )

    @property
    def workflow_injected_ids(self) -> list[str]:
        injected: list[str] = []
        for result in (self.communicate_score, self.create_plan):
            if result is None:
                continue
            injected.extend(list(result.injected))
        return injected


def _current_scores(state: StateModel) -> ScoreSnapshot:
    """Current scores for a baseline write -- measured ones only.

    ``score_snapshot`` would return seeded ``0`` placeholders on a
    ``plan_reconstruction`` state, defeating the downstream ``strict is None``
    abstention and overwriting a real baseline with zeros. The measured
    snapshot abstains (all-``None``) unless a scan measured the scores.
    """
    return measured_score_snapshot(state)


def _log_gate_changes(plan: PlanModel, action: str, detail: dict[str, object]) -> None:
    append_log_entry(plan, action, actor="system", detail=detail)


def _resolve_reconcile_display_phase(
    plan: PlanModel,
    state: StateModel,
    *,
    result: ReconcileResult,
    policy: object | None,
    preserve_triaged_execution: bool = False,
) -> str:
    """Derive the display phase from queue contents.

    Returns a SHORT display name (review, assessment, workflow, triage,
    execute, scan) — never a persisted mode.

    Keep this equivalent to ``snapshot._derive_display_phase`` for materialized
    plan states. See ``test_phase_derivation_equivalence_matrix``.
    """
    order = [
        item
        for item in coerce_sequence(plan["queue_order"])
        if isinstance(item, str) and item
    ]
    plan_start_scores = plan["plan_start_scores"]
    fresh_boundary = not plan_start_scores or (
        isinstance(plan_start_scores, dict) and bool(plan_start_scores.get("reset"))
    )

    # Subjective dimensions are not queue rows: initial review is owed
    # while any dimension is unscored, derived from visibility policy
    # rather than retired ``subjective::*`` mirrors (which load-time
    # migration strips and queue gating ignores).
    if policy is None:
        policy = compute_subjective_visibility(state, target_strict=95.0, plan=plan)
    # Objective/CI suppresses subjective lanes outright, including the
    # persisted-request fallback below.
    suppressed = subjective_synthesis_suppressed(state)
    unscored_ids = set(getattr(policy, "unscored_ids", ()) or ())
    has_initial_review = bool(unscored_ids) and not suppressed
    fresh_boundary = fresh_boundary or has_initial_review
    if not has_initial_review and not suppressed:
        # Fallback scan for persisted canonical requests whose dimension has
        # no ``dimension_scores`` entry: presence alone counts as initial review.
        issues_for_review = work_items_of(state) or coerce_mapping(state.get("issues"))
        initial_review_ids = {
            str(issue_id)
            for issue_id, issue in issues_for_review.items()
            if isinstance(issue, dict)
            and is_assessment_request(issue)
            and str(coerce_mapping(issue.get("detail")).get("reason", "")) == "unassessed"
        }
        has_initial_review = bool(initial_review_ids)
        fresh_boundary = fresh_boundary or bool(initial_review_ids)
    has_postflight_assessment = (
        bool(
            set(getattr(policy, "stale_ids", ()) or ())
            | set(getattr(policy, "under_target_ids", ()) or ())
        )
        and not has_initial_review
        and not suppressed
    )
    prefer_scan = any(item in _SCAN_PHASE_WORKFLOW_IDS for item in order)
    has_workflow = bool(result.workflow_injected_ids) or any(
        item in _POSTFLIGHT_WORKFLOW_IDS for item in order)
    has_triage = bool(
        (result.triage and (result.triage.injected or result.triage.deferred))
        or any(item.startswith("triage::") for item in order)
    )

    triage_snapshot = build_triage_snapshot(plan, state)
    triage_gated_review = (
        triage_snapshot.triage_has_run and not triage_snapshot.has_triage_in_queue
        and not triage_snapshot.is_triage_stale
        and bool(triage_snapshot.live_open_ids)
    )

    execution_ids = {
        item for item in order
        if not item.startswith(("subjective::", "workflow::", "triage::"))
        and item not in (coerce_mapping(plan["skipped"]))
    }
    issues = work_items_of(state) or coerce_mapping(state.get("issues"))
    promoted_execution_ids: set[str] = set()
    for issue_id in execution_ids:
        issue = issues.get(issue_id) if isinstance(issues, dict) else None
        if (
            isinstance(issue, dict)
            and issue.get("status") == Status.OPEN
            and not is_assessment_request(issue)
        ):
            promoted_execution_ids.add(issue_id)
    has_real_work = bool(execution_ids)
    if suppressed and not has_real_work:
        # Fresh mechanical work is not queued yet; mirror the snapshot,
        # which serves executable objectives regardless of queue_order.
        from amussis.engine.work_queue import has_executable_objective_work

        has_real_work = has_executable_objective_work(state, plan)
    has_review_postflight = triage_gated_review or (
        not has_real_work and bool(triage_open_review_ids(plan, state))
    )

    if preserve_triaged_execution or (suppressed and has_real_work):
        prefer_scan = False
        has_initial_review = False
        has_postflight_assessment = False
        has_workflow = False
        has_triage = False
        has_review_postflight = False

    ready_blockers = []
    triage_meta = coerce_mapping(plan["epic_triage_meta"])
    if (
        triage_meta.get("last_completed_at")
        and triage_snapshot.triage_has_run
        and not triage_snapshot.has_triage_in_queue
        and not triage_snapshot.is_triage_stale
    ):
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

    return derive_display_phase(
        LifecycleSignals(
            has_initial_review=has_initial_review,
            has_postflight_assessment=has_postflight_assessment,
            has_workflow=has_workflow,
            has_triage=has_triage,
            has_review_postflight=has_review_postflight,
            has_execution=has_real_work,
            fresh_boundary=fresh_boundary,
            prefer_scan=prefer_scan,
            has_reassessment_blockers=bool(ready_blockers)
            and not (suppressed and has_real_work),
            has_promoted_execution=has_promoted_execution_candidate(
                plan,
                promoted_execution_ids,
            ),
        )
    )


_MIGRATION_PRUNED_KEY: Literal["_subjective_migration_pruned"] = (
    "_subjective_migration_pruned"
)


def _migrate_prune_stale_subjective(plan: PlanModel) -> list[str]:
    """One-time migration: remove stale subjective:: items from queue_order.

    The old system re-injected stale subjective items on every reconcile
    (not just at boundaries).  With boundary-only sync, these won't be
    re-added, but old plan files may still have them.  Prune them so they
    don't pollute phase derivation.  Runs at most once per plan.
    """
    refresh_state = cast(dict[str, Any], plan).get("refresh_state")
    if not isinstance(refresh_state, dict):
        return []
    if refresh_state.get(_MIGRATION_PRUNED_KEY):
        return []
    queue_order = plan["queue_order"]
    stale_ids = [
        item_id
        for item_id in queue_order
        if isinstance(item_id, str) and item_id.startswith("subjective::")
    ]
    pruned = remove_queue_entries(plan, stale_ids)
    refresh_state[_MIGRATION_PRUNED_KEY] = True
    return pruned


def _prune_stale_review_queue_entries(
    plan: PlanModel,
    state: StateModel,
    *,
    known_ids: set[str] | None = None,
    has_unreadable_sibling: bool = False,
) -> list[str]:
    """Drop fixed review findings from queue placement without erasing history.

    A review id the scanned state never heard of stays queued when another
    language's state knows it (one plan is shared across per-language state
    files) or when a sibling state is unreadable (fail closed). ``known_ids=None``
    keeps single-state callers on the legacy prune-everything-absent rule.
    """
    live_review_ids = open_review_ids(state)
    issues = work_items_of(state) or coerce_mapping(state.get("issues"))
    stale_ids = []
    for issue_id in coerce_sequence(plan["queue_order"]):
        if not isinstance(issue_id, str):
            continue
        if not issue_id.startswith(("review::", "concerns::")):
            continue
        if issue_id in live_review_ids:
            continue
        # An id absent from this state may be live work owned by a
        # sibling language state. ``known_ids=None`` (single-state caller)
        # cannot distinguish dead from foreign-owned, so fail closed:
        # keep the queue entry. Dead ids still prune whenever the
        # cross-language union is supplied or the id is present here
        # with a non-open status.
        if known_ids is None and issue_id not in issues:
            continue
        if id_kept_from_other_language(
            state,
            issue_id,
            known_ids=known_ids,
            has_unreadable_sibling=has_unreadable_sibling,
        ):
            continue
        stale_ids.append(issue_id)
    return remove_queue_entries(plan, stale_ids)


def _prune_execute_synthetic_queue_entries(
    plan: PlanModel,
    *,
    force_rescan: bool,
) -> list[str]:
    """Clear planning residue from an ordinary persisted execute handoff."""
    if force_rescan:
        return []
    refresh_state = cast(dict[str, Any], plan).get("refresh_state")
    if not isinstance(refresh_state, dict) or refresh_state.get("lifecycle_phase") != "execute":
        return []
    return remove_queue_entries(
        plan,
        [
            issue_id
            for issue_id in coerce_sequence(plan["queue_order"])
            if isinstance(issue_id, str) and is_synthetic_id(issue_id)
        ],
    )


def _has_live_execution_work(plan: PlanModel, state: StateModel) -> bool:
    """Return whether an explicit queue entry still maps to open work state."""
    queued_ids = live_planned_queue_ids(plan)
    if not queued_ids:
        return False

    work_items = work_items_of(state) or coerce_mapping(state.get("issues"))
    for issue_id in queued_ids:
        issue = work_items.get(issue_id)
        if not isinstance(issue, dict):
            continue
        if issue.get("suppressed") or issue.get("status", Status.OPEN) != Status.OPEN:
            continue
        if is_assessment_request(issue):
            continue
        return True
    return False


def _persisted_execute_board_active(
    plan: PlanModel,
    state: StateModel,
    *,
    force_rescan: bool,
) -> bool:
    """Return whether a persisted execution handoff still owns reconciliation."""
    if force_rescan or not _has_live_execution_work(plan, state):
        return False
    refresh_state = cast(dict[str, Any], plan).get("refresh_state")
    return isinstance(refresh_state, dict) and refresh_state.get("lifecycle_phase") == "execute"


def live_planned_queue_empty(plan: PlanModel) -> bool:
    """Return True when queue_order has no remaining substantive items.

    Overrides/clusters are ownership metadata and never expand the live queue.
    """
    order = coerce_sequence(plan["queue_order"])
    skipped = coerce_mapping(plan.get("skipped"))
    return not any(
        isinstance(item_id, str)
        and item_id
        and item_id not in skipped
        and not is_synthetic_id(item_id)
        for item_id in order
    )


def _plan_view_without_queue_ids(
    plan: PlanModel,
    excluded_ids: frozenset[str],
) -> PlanModel:
    """Return a shallow plan view with *excluded_ids* out of the queue.

    Only the visibility-policy snapshot reads this view.  The real plan
    keeps its ``queue_order`` untouched: the excluded ids are live work
    that must stay queued, they simply must not make the queue look
    mid-cycle (or hide the objective backlog) at the boundary moment
    that queued them.
    """
    view = cast(dict[str, Any], dict(plan))
    view["queue_order"] = [
        issue_id
        for issue_id in coerce_sequence(plan["queue_order"])
        if issue_id not in excluded_ids
    ]
    return cast(PlanModel, view)


def reconcile_plan(
    plan: PlanModel,
    state: StateModel,
    *,
    target_strict: float,
    force_rescan: bool = False,
    defer_if_subjective_queued: bool = False,
    known_ids: set[str] | None = None,
    has_unreadable_sibling: bool = False,
    imported_review_ids: Collection[str] | None = None,
) -> ReconcileResult:
    """Run the shared boundary reconciliation pipeline.

    ``known_ids``/``has_unreadable_sibling`` carry the cross-language id union
    (and the fail-closed unreadable-sibling flag) collected by scan callers so
    the review queue prune cannot drop ids owned by sibling language states.
    Omit them for single-state callers (legacy behavior).

    ``imported_review_ids`` names review ids a review import has *just*
    appended to the queue, supplied only when the queue was boundary-ready
    immediately before that append.  Those ids must not starve the
    boundary block they arrived at: they are excluded from the queue the
    boundary gate and the visibility policy read (a queue holding only the
    just-imported review ids otherwise looks mid-cycle, and the
    plan-aware objective-backlog count collapses to zero, so neither
    ``workflow::create-plan`` nor the triage stages would inject until
    those ids drain as execution work).  Omit them for every non-import
    caller (legacy behavior).
    """
    result = ReconcileResult()

    result.protected_triage_flipped = clear_protected_triage_artifacts(plan, state)

    result.queue_entries_pruned = [
        *_migrate_prune_stale_subjective(plan),
        *_prune_execute_synthetic_queue_entries(
            plan,
            force_rescan=force_rescan,
        ),
        *_prune_stale_review_queue_entries(
            plan,
            state,
            known_ids=known_ids,
            has_unreadable_sibling=has_unreadable_sibling,
        ),
    ]
    if result.queue_entries_pruned:
        _log_gate_changes(
            plan,
            "prune_stale_queue_entries",
            {"pruned": list(result.queue_entries_pruned)},
        )

    preserve_triaged_execution = (
        not force_rescan
        and (
            has_live_triaged_execution_board(plan, state)
            or _persisted_execute_board_active(
                plan,
                state,
                force_rescan=force_rescan,
            )
        )
    )

    imported_ids = frozenset(imported_review_ids or ())
    policy_plan = (
        _plan_view_without_queue_ids(plan, imported_ids) if imported_ids else plan
    )
    policy = compute_subjective_visibility(
        state,
        target_strict=target_strict,
        plan=policy_plan,
    )

    if not preserve_triaged_execution:
        result.subjective = sync_subjective_dimensions(
            plan,
            state,
            policy=policy,
        )
        if result.subjective.changes:
            _log_gate_changes(plan, "sync_subjective", {"changes": True})

    at_queue_boundary = live_planned_queue_empty(policy_plan) or force_rescan
    if at_queue_boundary:
        result.auto_cluster_changes = int(
            auto_cluster_issues(
                plan,
                state,
                target_strict=target_strict,
                policy=policy,
            )
        )
        if result.auto_cluster_changes:
            _log_gate_changes(plan, "auto_cluster", {"changes": True})

        result.communicate_score = sync_communicate_score_needed(
            plan,
            state,
            policy=policy,
            current_scores=_current_scores(state),
            defer_if_subjective_queued=defer_if_subjective_queued,
        )
        if result.communicate_score.changes:
            _log_gate_changes(plan, "sync_communicate_score", {"auto_resolved": True})
            if result.communicate_score.auto_resolved:
                result.checkpoint_plan_start = dict(coerce_mapping(plan["plan_start_scores"]))
                result.checkpoint_prev_start = dict(
                    coerce_mapping(plan.get("previous_plan_start_scores"))
                )

        result.create_plan = sync_create_plan_needed(
            plan,
            state,
            policy=policy,
        )
        if result.create_plan.changes:
            _log_gate_changes(plan, "sync_create_plan", {"injected": True})

        result.triage = sync_triage_needed(
            plan,
            state,
            policy=policy,
        )
        if result.triage.injected:
            _log_gate_changes(plan, "sync_triage", {"injected": True})

    # Phase cleanup runs BEFORE display-phase derivation: pruned
    # synthetics must not inflate the persisted phase/progress for one
    # cycle. The cleanup targets the phase the queue is transitioning
    # into; derive it from the pre-cleanup queue first, prune, then
    # re-derive so the persisted phase reflects the post-cleanup queue.
    pre_cleanup_phase = _resolve_reconcile_display_phase(
        plan,
        state,
        result=result,
        policy=policy,
        preserve_triaged_execution=preserve_triaged_execution,
    )
    result.phase_cleanup_pruned = prune_synthetic_for_phase(
        plan, pre_cleanup_phase
    )
    result.lifecycle_phase = _resolve_reconcile_display_phase(
        plan,
        state,
        result=result,
        policy=policy,
        preserve_triaged_execution=preserve_triaged_execution,
    )
    mode = user_facing_mode(result.lifecycle_phase)
    result.lifecycle_phase_changed = _set_lifecycle_phase(plan, mode)
    if result.lifecycle_phase_changed:
        _log_gate_changes(
            plan,
            "sync_lifecycle_phase",
            {"phase": result.lifecycle_phase},
        )
    if result.phase_cleanup_pruned:
        _log_gate_changes(
            plan,
            "phase_transition_cleanup",
            {
                "phase": result.lifecycle_phase,
                "pruned": list(result.phase_cleanup_pruned),
            },
        )

    return result


__all__ = ["ReconcileResult", "live_planned_queue_empty", "reconcile_plan"]
