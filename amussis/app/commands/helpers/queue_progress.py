"""Plan-aware queue progress and frozen score display helpers."""

from __future__ import annotations

import enum
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from amussis.app.commands.helpers.dynamic_loaders import load_score_update_module
from amussis.app.commands.helpers.queue_frozen_scores import (
    get_plan_start_strict,
    plan_scores_qualification,
    plan_start_qualification,
    print_frozen_score_with_queue_context,
    print_objective_drained_banner,
)
from amussis.app.commands.helpers.queue_progress_breakdown import (
    count_queue_categories,
    count_stale_plan_ordered,
    focus_cluster_summary,
    non_queued_objective_backlog,
)
from amussis.app.commands.helpers.queue_progress_render import (
    format_partial_baseline_note,
    format_plan_delta,
    format_queue_block,
    format_queue_headline,
)
from amussis.base.coercions import coerce_mapping, coerce_sequence
from amussis.base.exception_sets import PLAN_LOAD_EXCEPTIONS
from amussis.state_ops import objective_backlog_count, scan_path_of
from amussis.state_io import work_items_of
from amussis.engine.plan_state import PlanModel
from amussis.state_io import StateModel
from amussis.engine.plan_state import load_plan
from amussis.engine.work_queue import (
    QueueBuildOptions,
    build_execution_queue,
    cluster_exists,
    collapse_clusters,
    filter_cluster_focus,
    queue_context,
)
from amussis.state_scoring import ScoreSnapshot, measured_score_snapshot

_logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from amussis.engine.work_queue import QueueContext, QueueSnapshot, WorkQueueItem


def plan_ordered_in_queue(items: Sequence[WorkQueueItem], plan: Mapping[str, Any]) -> int:
    """Count queue entries the plan orders, in **queue** units.

    The headline reads ``Queue: N items (M planned)``, so ``M > N`` is a
    contradiction -- and it is what the previous count produced: ``queue_total``
    is the collapsed queue length while ``plan_ordered`` was the raw
    ``queue_order`` id count. Twenty-five ordered issues behind five cluster
    meta-items rendered as ``Queue: 5 items (25 planned)``.

    A plain item counts when its id is ordered; a collapsed cluster counts once
    when *any* member is ordered. Both call sites that render the headline
    (``status`` via :func:`build_queue_breakdown`, ``plan queue``) use this, so
    the two can never disagree.
    """
    if not plan:
        return 0
    skipped_ids = set(coerce_mapping(plan.get("skipped")).keys())
    ordered = {
        fid
        for fid in coerce_sequence(plan.get("queue_order"))
        if fid not in skipped_ids
    }
    if not ordered:
        return 0
    count = 0
    for item in items:
        ids = {item.get("id")}
        members = item.get("members")
        if isinstance(members, list):
            ids.update(
                member.get("id") for member in members if isinstance(member, dict)
            )
        if ids & ordered:
            count += 1
    return count


def _empty_cluster_reason(
    cluster: str, cluster_data: Mapping[str, Any], member_count: int
) -> str:
    policy = str(cluster_data.get("execution_policy") or "")
    status = str(cluster_data.get("execution_status") or "")
    member_word = "member" if member_count == 1 else "members"
    if status != "active" and (
        policy == "planned_only" or status in {"review", "deferred"}
    ):
        return (
            f"Cluster '{cluster}' is planned-only with {member_count} "
            f"recorded {member_word}, but none are in the execution queue."
        )
    return (
        f"Cluster '{cluster}' has {member_count} recorded {member_word}, "
        "but none are in the execution queue for this view."
    )


def cluster_absent_from_execution_reason(
    plan: Mapping[str, Any] | None,
    cluster: str | None,
) -> str | None:
    """Why a named cluster renders empty, for the empty-state line.

    Callers invoke this only when the focused view is already empty.  A
    planned-only cluster (or one still in ``review``/``deferred``) explains
    the absence: its recorded members have not entered the execution
    queue, so the drill-in is truthfully empty rather than serving the
    items that happen to be queued instead.
    """
    if not plan or not cluster or not cluster_exists(plan, cluster):
        return None
    cluster_data = coerce_mapping(coerce_mapping(plan.get("clusters")).get(cluster))
    member_ids = set(coerce_sequence(cluster_data.get("issue_ids")))
    if not member_ids:
        return f"Cluster '{cluster}' has no member issues recorded in the plan."
    return _empty_cluster_reason(cluster, cluster_data, len(member_ids))


@dataclass(frozen=True)
class QueueBreakdown:
    """All numbers needed to render the standardized queue display."""

    queue_total: int = 0
    plan_ordered: int = 0
    stale_plan_ordered: int = 0
    skipped: int = 0
    subjective: int = 0
    workflow: int = 0
    objective_backlog: int = 0
    lifecycle_phase: str | None = None
    focus_cluster: str | None = None
    focus_cluster_count: int = 0
    focus_cluster_total: int = 0
    focus_queue_total: int | None = None
    focus_ephemeral: bool = False
    focus_plan_ordered: int = 0
    non_queued_objective_backlog: int = 0

    @property
    def display_total(self) -> int:
        """The count the headline must show: the focused view when one applies.

        ``focus_queue_total`` is set only when a cluster focus actually applies
        (a name the plan carries), so an explicit ``--cluster`` filter is
        reflected here even without a persisted ``active_cluster``.
        """
        if self.focus_queue_total is not None:
            return self.focus_queue_total
        return self.queue_total

    @property
    def display_plan_ordered(self) -> int:
        if self.focus_queue_total is not None:
            return self.focus_plan_ordered
        return self.plan_ordered

    @property
    def objective_actionable(self) -> int:
        """Objective items only — excludes subjective and workflow.

        This is the count used by :func:`score_display_mode` to decide
        frozen vs live display.  Do not use it directly for gating —
        use ``score_display_mode()`` instead.
        """
        if self.lifecycle_phase in {
            "scan", "review_initial", "review", "assessment", "workflow", "triage",
        }:
            return 0
        return max(0, self.queue_total - self.subjective - self.workflow)


class ScoreDisplayMode(enum.Enum):
    """How to display the score given the current plan cycle and queue state.

    - ``FROZEN``: objective work remains → show frozen plan-start score.
    - ``PHASE_TRANSITION``: objective work is drained (``objective_backlog``
      is zero) and a post-execution phase still has work → show live scores
      plus the transition banner.
    - ``LIVE``: no plan cycle, queue clear, or scan phase → live scores.
      ``review_initial`` is never LIVE (FROZEN, then PHASE_TRANSITION).
    """
    FROZEN = "frozen"
    PHASE_TRANSITION = "phase_transition"
    LIVE = "live"


def score_display_mode(
    breakdown: QueueBreakdown | None,
    plan_start_strict: float | None,
) -> ScoreDisplayMode:
    """Determine the score display mode from breakdown + plan-start score.

    This is the **single source of truth** for the frozen-vs-live decision.
    Every call site (status, scan reveal, next nudges, plan reconcile, plan
    nudge) must use this instead of ad-hoc count checks.
    """
    if plan_start_strict is None:
        return ScoreDisplayMode.LIVE
    if breakdown is None:
        return ScoreDisplayMode.LIVE
    if breakdown.queue_total == 0:
        return ScoreDisplayMode.LIVE
    phase = breakdown.lifecycle_phase
    if phase == "scan":
        return ScoreDisplayMode.LIVE
    if phase == "execute":
        return ScoreDisplayMode.FROZEN
    if phase == "review_initial":
        if breakdown.objective_backlog > 0:
            return ScoreDisplayMode.FROZEN
        return ScoreDisplayMode.PHASE_TRANSITION
    if breakdown.objective_backlog > 0:
        return ScoreDisplayMode.FROZEN
    if phase in {"review", "assessment", "workflow", "triage"}:
        return ScoreDisplayMode.PHASE_TRANSITION
    if breakdown.objective_actionable > 0:
        return ScoreDisplayMode.FROZEN
    if breakdown.queue_total > 0:
        return ScoreDisplayMode.PHASE_TRANSITION
    return ScoreDisplayMode.LIVE


def _resolve_context(
    state: StateModel,
    plan: PlanModel | None,
    context: QueueContext | None,
) -> tuple[QueueContext, PlanModel | None]:
    if context is not None:
        return context, context.plan
    return queue_context(state, plan=plan), plan


def _build_queue_items(
    state: StateModel,
    *,
    effective_plan: PlanModel | None,
    context: QueueContext | None,
    ctx: QueueContext,
) -> list[WorkQueueItem]:
    result = build_execution_queue(
        state,
        options=QueueBuildOptions(
            status="open",
            count=None,
            plan=effective_plan if context is None else None,
            include_skipped=False,
            subjective_threshold=(
                context.target_strict
                if context is not None
                else QueueBuildOptions().subjective_threshold
            ),
            context=ctx,
        ),
    )
    return result.get("items", [])


def _collapsed_items(
    canonical_items: list[WorkQueueItem],
    effective_plan: PlanModel | None,
) -> list[WorkQueueItem]:
    if effective_plan and not effective_plan.get("active_cluster"):
        return collapse_clusters(canonical_items, effective_plan)
    return canonical_items


def _plan_queue_counts(
    items: list[WorkQueueItem],
    effective_plan: PlanModel | None,
    snapshot: QueueSnapshot,
) -> tuple[int, int, int]:
    if not effective_plan:
        return 0, 0, 0
    skipped = len(coerce_mapping(effective_plan.get("skipped")))
    plan_ordered = plan_ordered_in_queue(items, effective_plan)
    stale_plan_ordered = count_stale_plan_ordered(effective_plan, snapshot)
    return plan_ordered, stale_plan_ordered, skipped


def _objective_backlog_total(
    state: StateModel,
    all_issues: Mapping[str, Any],
    effective_plan: PlanModel | None,
) -> int:
    return objective_backlog_count(
        all_issues,
        scan_path_of(state),
        skipped_ids=set(coerce_mapping((effective_plan or {}).get("skipped")).keys()),
    )


def _focus_ephemeral(
    focus_cluster: str | None, effective_plan: PlanModel | None
) -> bool:
    return focus_cluster is not None and focus_cluster != (
        effective_plan or {}
    ).get("active_cluster")


def plan_aware_queue_breakdown(
    state: StateModel,
    plan: PlanModel | None = None,
    *,
    context: QueueContext | None = None,
    focus: str | None = None,
    focus_resolved: bool = False,
) -> QueueBreakdown:
    """Build a full :class:`QueueBreakdown` from a single ``build_work_queue`` call.

    When *context* is provided, its ``plan`` and ``policy`` are forwarded to
    ``build_work_queue`` so the counts agree with the caller's resolution.

    *focus* is the cluster whose members the caller is about to render (``next``
    resolves it with :func:`~amussis.app.commands.next.flow_helpers.resolve_cluster_focus`).
    It only affects the display numbers (``display_total`` /
    ``display_plan_ordered``); ``queue_total`` and the lifecycle counts stay
    whole-queue, so gating cannot be fooled by a drained focused cluster.

    The focus banner (``focus_cluster*``) names the cluster the caller is
    rendering, not whatever ``active_cluster`` the plan happens to carry.
    With *focus_resolved* the caller asserts *focus* is the resolved
    selection — a ``None`` then means "no cluster focus" even when the plan
    has an active one (``next --scope``).  Callers that do not resolve keep
    the historical fallback to the persisted ``active_cluster``.
    """
    ctx, effective_plan = _resolve_context(state, plan, context)
    items = _build_queue_items(
        state, effective_plan=effective_plan, context=context, ctx=ctx
    )
    snapshot = ctx.snapshot
    lifecycle_phase = snapshot.phase
    canonical_items = items
    items = _collapsed_items(canonical_items, effective_plan)

    queue_total = len(items)
    subjective, workflow = count_queue_categories(items)
    plan_ordered, stale_plan_ordered, skipped = _plan_queue_counts(
        items, effective_plan, snapshot
    )
    focus_queue_total, focus_plan_ordered = _focus_queue_counts(
        canonical_items, effective_plan, focus
    )

    all_issues = work_items_of(state) or coerce_mapping(state.get("issues"))
    objective_backlog = _objective_backlog_total(state, all_issues, effective_plan)
    non_queued_backlog = non_queued_objective_backlog(
        objective_backlog, canonical_items, lifecycle_phase
    )
    focus_cluster, focus_cluster_count, focus_cluster_total = focus_cluster_summary(
        effective_plan,
        focus=focus,
        focus_resolved=focus_resolved,
        all_issues=all_issues,
    )

    return QueueBreakdown(
        queue_total=queue_total,
        plan_ordered=plan_ordered,
        stale_plan_ordered=stale_plan_ordered,
        skipped=skipped,
        subjective=subjective,
        workflow=workflow,
        objective_backlog=objective_backlog,
        lifecycle_phase=lifecycle_phase,
        focus_cluster=focus_cluster,
        focus_cluster_count=focus_cluster_count,
        focus_cluster_total=focus_cluster_total,
        focus_queue_total=focus_queue_total,
        focus_ephemeral=_focus_ephemeral(focus_cluster, effective_plan),
        focus_plan_ordered=focus_plan_ordered,
        non_queued_objective_backlog=non_queued_backlog,
    )


def _focus_queue_counts(
    canonical_items: Sequence[Mapping[str, Any]],
    effective_plan: PlanModel | None,
    focus: str | None,
) -> tuple[int | None, int]:
    """Return the focused queue size and planned count, or ``(None, 0)``."""
    if effective_plan and focus and cluster_exists(effective_plan, focus):
        focused = filter_cluster_focus(canonical_items, effective_plan, focus)
        return len(focused), plan_ordered_in_queue(focused, effective_plan)
    return None, 0


def print_execution_or_reveal(
    state: StateModel,
    prev: ScoreSnapshot,
    plan: PlanModel | None,
) -> None:
    """Context-aware score display using :func:`score_display_mode`."""
    frozen_strict = get_plan_start_strict(plan)
    breakdown: QueueBreakdown | None = None

    if frozen_strict is not None:
        try:
            breakdown = plan_aware_queue_breakdown(state, plan)
        except PLAN_LOAD_EXCEPTIONS:
            _logger.debug("queue breakdown computation skipped", exc_info=True)

    mode = score_display_mode(breakdown, frozen_strict)

    if mode is ScoreDisplayMode.FROZEN:
        assert frozen_strict is not None
        assert breakdown is not None
        print_frozen_score_with_queue_context(
            breakdown,
            frozen_strict=frozen_strict,
            live_score=measured_score_snapshot(state).strict,
            frozen_qualification=plan_start_qualification(plan),
        )
        return

    score_update_mod = load_score_update_module()
    score_update_mod.print_score_update(state, prev)

    if mode is ScoreDisplayMode.PHASE_TRANSITION:
        assert frozen_strict is not None and breakdown is not None
        print_objective_drained_banner(
            frozen_strict,
            breakdown.queue_total,
            breakdown,
            frozen_qualification=plan_start_qualification(plan),
        )


def show_score_with_plan_context(
    state: StateModel, prev: ScoreSnapshot, *, read_only: bool = False
) -> None:
    """Load plan (best-effort) and show frozen or live score context.

    Encapsulates the common load_plan + PLAN_LOAD_EXCEPTIONS + reveal
    choreography so command modules don't each repeat it. ``read_only`` keeps
    a preview from preserving pre-repair plan copies while displaying.
    """
    try:
        plan = load_plan(read_only=read_only)
    except PLAN_LOAD_EXCEPTIONS as exc:
        _logger.debug("score display skipped plan-aware context", exc_info=exc)
        plan = None
    print_execution_or_reveal(state, prev, plan)


__all__ = [
    "QueueBreakdown",
    "ScoreDisplayMode",
    "cluster_absent_from_execution_reason",
    "format_partial_baseline_note",
    "format_plan_delta",
    "format_queue_block",
    "format_queue_headline",
    "get_plan_start_strict",
    "plan_scores_qualification",
    "plan_start_qualification",
    "plan_aware_queue_breakdown",
    "plan_ordered_in_queue",
    "print_execution_or_reveal",
    "print_objective_drained_banner",
    "print_frozen_score_with_queue_context",
    "score_display_mode",
    "show_score_with_plan_context",
]
