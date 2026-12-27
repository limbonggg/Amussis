"""Shared boundary-triggered plan reconciliation pipeline."""

from __future__ import annotations

from collections.abc import Collection
from typing import Any, Literal, cast

from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.config import DEFAULT_TARGET_STRICT_SCORE
from amussis.base.enums import Status
from amussis.engine.contracts.state_reads import work_items_of
from amussis.engine.contracts.state_types import StateModel
from amussis.engine._plan.operations.cluster.auto import auto_cluster_issues
from amussis.engine._plan.schema.constants import is_synthetic_id
from amussis.engine._plan.operations.meta import append_log_entry
from amussis.engine._plan.operations.queue import remove_queue_entries
from amussis.engine._plan.policy.stale import (
    id_kept_from_other_language,
    open_review_ids,
)
from amussis.engine._plan.policy.subjective import SubjectiveVisibility, compute_subjective_visibility
from amussis.engine._plan.lifecycle.mode import (
    has_live_triaged_execution_board,
    user_facing_mode,
)
from amussis.engine._plan.lifecycle.refresh_markers import _set_lifecycle_phase
from amussis.engine.contracts.plan_types import PlanModel
from amussis.engine._plan.schema import live_planned_queue_ids
from amussis.engine._plan.sync.dimensions import sync_subjective_dimensions
from amussis.engine._plan.sync.display_phase import resolve_reconcile_display_phase
from amussis.engine._plan.sync.phase_cleanup import prune_synthetic_for_phase
from amussis.engine._plan.sync.pipeline_result import ReconcileResult
from amussis.engine._plan.sync.triage import sync_triage_needed
from amussis.engine._plan.sync.workflow import (
    sync_communicate_score_needed,
    sync_create_plan_needed,
)
from amussis.engine._plan.triage.protection import clear_protected_triage_artifacts
from amussis.engine.contracts.issues import is_assessment_request
from amussis.state_scoring import ScoreSnapshot, measured_score_snapshot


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
    target_strict: float = DEFAULT_TARGET_STRICT_SCORE,
) -> str:
    """Derive the display phase from queue contents.

    Returns a SHORT display name (review, assessment, workflow, triage,
    execute, scan) — never a persisted mode.

    Keep this equivalent to ``snapshot._derive_display_phase`` for materialized
    plan states. See ``test_phase_derivation_equivalence_matrix``.
    """
    return resolve_reconcile_display_phase(
        plan,
        state,
        result=result,
        policy=policy,
        preserve_triaged_execution=preserve_triaged_execution,
        target_strict=target_strict,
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


def _apply_queue_prunes(
    plan: PlanModel,
    state: StateModel,
    *,
    force_rescan: bool,
    known_ids: set[str] | None,
    has_unreadable_sibling: bool,
) -> list[str]:
    """Run the ordered stale-queue prune passes and log any removals."""
    pruned = [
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
    if pruned:
        _log_gate_changes(
            plan,
            "prune_stale_queue_entries",
            {"pruned": list(pruned)},
        )
    return pruned


def _preserve_triaged_execution(
    plan: PlanModel,
    state: StateModel,
    *,
    force_rescan: bool,
) -> bool:
    """Return whether an active triaged or execute board owns reconciliation."""
    return not force_rescan and (
        has_live_triaged_execution_board(plan, state)
        or _persisted_execute_board_active(
            plan,
            state,
            force_rescan=force_rescan,
        )
    )


def _run_boundary_syncs(
    plan: PlanModel,
    state: StateModel,
    *,
    result: ReconcileResult,
    policy: SubjectiveVisibility,
    target_strict: float,
    defer_if_subjective_queued: bool,
) -> None:
    """Run the boundary-triggered auto-cluster and workflow queue syncs."""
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
            result.checkpoint_plan_start = dict(
                coerce_mapping(plan["plan_start_scores"])
            )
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


def _apply_phase_cleanup_and_lifecycle(
    plan: PlanModel,
    state: StateModel,
    *,
    result: ReconcileResult,
    policy: SubjectiveVisibility,
    preserve_triaged_execution: bool,
    target_strict: float,
) -> None:
    """Prune stale synthetics for the target phase and persist the mode."""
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
        target_strict=target_strict,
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
        target_strict=target_strict,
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

    result.queue_entries_pruned = _apply_queue_prunes(
        plan,
        state,
        force_rescan=force_rescan,
        known_ids=known_ids,
        has_unreadable_sibling=has_unreadable_sibling,
    )

    preserve_triaged_execution = _preserve_triaged_execution(
        plan,
        state,
        force_rescan=force_rescan,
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

    from amussis.engine.work_queue import queue_boundary_ready

    at_queue_boundary = (
        queue_boundary_ready(
            state,
            policy_plan,
            other_state_ids=known_ids,
            has_unreadable_sibling=has_unreadable_sibling,
        )
        or force_rescan
    )
    if at_queue_boundary:
        _run_boundary_syncs(
            plan,
            state,
            result=result,
            policy=policy,
            target_strict=target_strict,
            defer_if_subjective_queued=defer_if_subjective_queued,
        )

    _apply_phase_cleanup_and_lifecycle(
        plan,
        state,
        result=result,
        policy=policy,
        preserve_triaged_execution=preserve_triaged_execution,
        target_strict=target_strict,
    )

    return result


__all__ = ["ReconcileResult", "live_planned_queue_empty", "reconcile_plan"]
