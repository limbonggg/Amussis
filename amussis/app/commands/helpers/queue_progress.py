"""Plan-aware queue progress and frozen score display helpers."""

from __future__ import annotations

import enum
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from amussis.app.commands.helpers.dynamic_loaders import load_score_update_module
from amussis.app.commands.helpers.queue_progress_render import (
    format_plan_delta,
    format_queue_block,
    format_queue_headline,
)
from amussis.base.coercions import coerce_mapping, coerce_percent, coerce_sequence
from amussis.base.enums import Status
from amussis.base.exception_sets import PLAN_LOAD_EXCEPTIONS
from amussis.base.output.terminal import colorize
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
    is_subjective_queue_item,
    queue_context,
)
from amussis.state_scoring import ScoreSnapshot, measured_score_snapshot

_logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from amussis.engine.work_queue import QueueContext, WorkQueueItem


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
    policy = str(cluster_data.get("execution_policy") or "")
    status = str(cluster_data.get("execution_status") or "")
    member_word = "member" if len(member_ids) == 1 else "members"
    if status != "active" and (
        policy == "planned_only" or status in {"review", "deferred"}
    ):
        return (
            f"Cluster '{cluster}' is planned-only with {len(member_ids)} "
            f"recorded {member_word}, but none are in the execution queue."
        )
    return (
        f"Cluster '{cluster}' has {len(member_ids)} recorded {member_word}, "
        "but none are in the execution queue for this view."
    )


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
    effective_plan = context.plan if context is not None else plan

    ctx = context if context is not None else queue_context(state, plan=effective_plan)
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

    items = result.get("items", [])
    snapshot = ctx.snapshot
    lifecycle_phase = snapshot.phase
    canonical_items = items
    if effective_plan and not effective_plan.get("active_cluster"):
        items = collapse_clusters(items, effective_plan)

    queue_total = len(items)

    subjective = sum(
        1 for item in items
        if is_subjective_queue_item(item)
    )
    workflow = sum(
        1 for item in items
        if item.get("kind") in ("workflow_stage", "workflow_action")
    )

    plan_ordered = 0
    stale_plan_ordered = 0
    skipped = 0
    if effective_plan:
        skipped = len(coerce_mapping(effective_plan.get("skipped")))
        plan_ordered = plan_ordered_in_queue(items, effective_plan)
        queue_order = coerce_sequence(effective_plan.get("queue_order"))
        skipped_ids = set(coerce_mapping(effective_plan.get("skipped")).keys())
        current_item_ids = _snapshot_item_ids(snapshot)
        if current_item_ids is not None:
            stale_plan_ordered = sum(
                1 for fid in queue_order
                if fid not in skipped_ids and fid not in current_item_ids
            )

    focus_queue_total: int | None = None
    focus_plan_ordered = 0
    if effective_plan and focus and cluster_exists(effective_plan, focus):
        focused = filter_cluster_focus(canonical_items, effective_plan, focus)
        focus_queue_total = len(focused)
        focus_plan_ordered = plan_ordered_in_queue(focused, effective_plan)

    all_issues = work_items_of(state) or coerce_mapping(state.get("issues"))
    objective_backlog = objective_backlog_count(
        all_issues,
        scan_path_of(state),
        skipped_ids=set(coerce_mapping((effective_plan or {}).get("skipped")).keys()),
    )

    focus_cluster = None
    focus_cluster_count = 0
    focus_cluster_total = 0
    if effective_plan:
        active = focus if focus_resolved else (focus or effective_plan.get("active_cluster"))
        if active:
            cluster_data = coerce_mapping(coerce_mapping(effective_plan.get("clusters")).get(active))
            cluster_member_ids = set(coerce_sequence(cluster_data.get("issue_ids")))
            if cluster_member_ids:
                focus_cluster = active
                focus_cluster_total = len(cluster_member_ids)
                open_issues = {
                    fid
                    for fid, f in all_issues.items()
                    if f.get("status") == Status.OPEN
                }
                focus_cluster_count = len(cluster_member_ids & open_issues)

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
        focus_ephemeral=(
            focus_cluster is not None
            and focus_cluster != (effective_plan or {}).get("active_cluster")
        ),
        focus_plan_ordered=focus_plan_ordered,
    )


def _snapshot_item_ids(snapshot: object) -> set[str] | None:
    """Return all live queue item IDs represented by a snapshot.

    When tests stub ``snapshot`` with only a ``phase`` attribute, return
    ``None``: with no partition evidence, nothing can be called stale.
    """
    partition_names = (
        "execution_items",
        "backlog_items",
        "all_objective_items",
        "all_initial_review_items",
        "all_postflight_assessment_items",
        "all_postflight_review_items",
        "all_scan_items",
        "all_postflight_workflow_items",
        "all_postflight_triage_items",
    )
    item_ids: set[str] = set()
    saw_partition = False
    for name in partition_names:
        items = getattr(snapshot, name, None)
        if items is None:
            continue
        saw_partition = True
        for item in items:
            if isinstance(item, dict):
                item_id = item.get("id")
                if isinstance(item_id, str) and item_id:
                    item_ids.add(item_id)
    if not saw_partition:
        return None
    return item_ids


def get_plan_start_strict(plan: Mapping[str, Any] | None) -> float | None:
    """Extract the frozen plan-start strict score, or None if unset.

    ``plan_start_scores`` is persisted input: a hand-edited plan.json, a corrupt
    write, or an older version can put a string, a boolean or an out-of-domain
    number there, and ``format_plan_delta`` would either TypeError or print a
    fabricated delta. Reading through ``coerce_percent`` treats anything that
    is not a real percentage as "no frozen score" -- the same honest fallback
    every score reader already uses.
    """
    if not plan:
        return None
    raw: object = plan.get("plan_start_scores")
    if not isinstance(raw, dict):
        return None
    if raw.get("reset"):
        return None
    return coerce_percent(raw.get("strict"))


def print_frozen_score_with_queue_context(
    breakdown: QueueBreakdown,
    *,
    frozen_strict: float,
    live_score: float | None = None,
) -> None:
    """Show frozen plan-start score + queue progress.

    Only call from a ``ScoreDisplayMode.FROZEN`` path — assumes objective
    work remains in the queue.
    """
    block = format_queue_block(breakdown, frozen_score=frozen_strict, live_score=live_score)
    print()
    for text, style in block:
        print(colorize(text, style))
    moved = live_score is not None and format_plan_delta(live_score, frozen_strict)
    if moved:
        print(colorize(
            "  Live score above reflects changes since plan start; the final"
            " verified score is measured when the queue is clear and you run"
            " `amussis scan`.",
            "dim",
        ))
    else:
        print(colorize(
            "  The live score updates as imports and scans land; the final"
            " verified score is measured when the queue is clear and you run"
            " `amussis scan`.",
            "dim",
        ))


def print_objective_drained_banner(
    frozen_strict: float,
    remaining: int,
    breakdown: QueueBreakdown,
) -> None:
    """Show a phase-transition banner when objective work is drained."""
    kind_labels: list[str] = []
    if breakdown.subjective > 0:
        kind_labels.append("subjective")
    if breakdown.workflow > 0:
        kind_labels.append("workflow")
    kind_desc = " + ".join(kind_labels) if kind_labels else "non-objective"
    verb = "remains" if remaining == 1 else "remain"
    noun = "item" if remaining == 1 else "items"
    print(colorize(
        f"\n  Objective queue complete (plan-start was {frozen_strict:.1f})."
        f" {remaining} {kind_desc} {noun} {verb}.",
        "cyan",
    ))
    print(colorize(
        "  Run `amussis next` for remaining work,"
        " then `amussis scan` to finalize.",
        "dim",
    ))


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
        )
        return

    score_update_mod = load_score_update_module()
    score_update_mod.print_score_update(state, prev)

    if mode is ScoreDisplayMode.PHASE_TRANSITION:
        assert frozen_strict is not None and breakdown is not None
        print_objective_drained_banner(frozen_strict, breakdown.queue_total, breakdown)


def show_score_with_plan_context(state: StateModel, prev: ScoreSnapshot) -> None:
    """Load plan (best-effort) and show frozen or live score context.

    Encapsulates the common load_plan + PLAN_LOAD_EXCEPTIONS + reveal
    choreography so command modules don't each repeat it.
    """
    try:
        plan = load_plan()
    except PLAN_LOAD_EXCEPTIONS as exc:
        _logger.debug("score display skipped plan-aware context", exc_info=exc)
        plan = None
    print_execution_or_reveal(state, prev, plan)


__all__ = [
    "QueueBreakdown",
    "ScoreDisplayMode",
    "cluster_absent_from_execution_reason",
    "format_plan_delta",
    "format_queue_block",
    "format_queue_headline",
    "get_plan_start_strict",
    "plan_aware_queue_breakdown",
    "plan_ordered_in_queue",
    "print_execution_or_reveal",
    "print_objective_drained_banner",
    "print_frozen_score_with_queue_context",
    "score_display_mode",
    "show_score_with_plan_context",
]
