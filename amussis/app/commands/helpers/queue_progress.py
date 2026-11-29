"""Plan-aware queue progress and frozen score display helpers."""

from __future__ import annotations

import enum
import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

from amussis.app.commands.helpers.dynamic_loaders import load_score_update_module
from amussis.app.commands.helpers.queue_progress_render import (
    format_plan_delta,
    format_queue_block,
    format_queue_headline,
)
from amussis.base.coercions import coerce_mapping, coerce_percent, coerce_sequence
from amussis.base.exception_sets import PLAN_LOAD_EXCEPTIONS
from amussis.base.output.terminal import colorize
from amussis.engine._state.scope import objective_backlog_count, scan_path_of
from amussis.engine._state.schema import work_items_of
from amussis.engine._work_queue.context import queue_context
from amussis.engine._work_queue.core import QueueBuildOptions
from amussis.engine._work_queue.helpers import is_subjective_queue_item
from amussis.engine.plan_state import load_plan
from amussis.engine.planning.queue_policy import build_execution_queue
from amussis.engine.work_queue import cluster_exists, collapse_clusters, filter_cluster_focus
from amussis.state_scoring import measured_score_snapshot

_logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from amussis.engine._work_queue.context import QueueContext


def plan_ordered_in_queue(items, plan: dict) -> int:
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


# ---------------------------------------------------------------------------
# QueueBreakdown — single source of truth for queue numbers
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class QueueBreakdown:
    """All numbers needed to render the standardized queue display."""

    queue_total: int = 0
    plan_ordered: int = 0
    stale_plan_ordered: int = 0
    skipped: int = 0
    subjective: int = 0
    workflow: int = 0
    #: Open, in-scope defect work that still needs action, independent of the
    #: current phase (see :func:`~amussis.engine._state.scope.objective_backlog_count`).
    #: This is the same population the status screen counts as "open
    #: (in-scope)", restricted to defect work and excluding ids the user
    #: attested out via ``plan.skipped``, so a sentence claiming the objective
    #: queue is complete can be checked against it.  ``objective_actionable``
    #: cannot serve that purpose: it is deliberately zero outside the execute
    #: phase, and ``snapshot.objective_in_scope_count`` cannot either: it drops
    #: low-confidence and zone-downgraded findings.
    objective_backlog: int = 0
    lifecycle_phase: str | None = None
    focus_cluster: str | None = None
    focus_cluster_count: int = 0
    focus_cluster_total: int = 0
    #: Queue size ``next`` actually renders while *focus_cluster* is active.
    #: ``queue_total`` stays the canonical (whole-queue) count so lifecycle
    #: gating still sees work outside the focused cluster; the headline uses
    #: this instead, because a focused view listing five items must not claim
    #: "Queue: 25 items".
    focus_queue_total: int | None = None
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


# ---------------------------------------------------------------------------
# ScoreDisplayMode — single decision point for frozen vs live score display
# ---------------------------------------------------------------------------

class ScoreDisplayMode(enum.Enum):
    """How to display the score given the current plan cycle and queue state.

    - ``FROZEN``: objective work remains → show frozen plan-start score.
    - ``PHASE_TRANSITION``: objective work is drained (``objective_backlog``
      is zero) and a post-execution phase still has work → show live scores
      plus the transition banner.
    - ``LIVE``: no active plan cycle, the queue is fully clear, the scan phase
      is active, or the initial review has not finished yet → show live scores
      with no transition claim.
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
        return ScoreDisplayMode.LIVE  # Queue fully drained — always live (#441)
    phase = breakdown.lifecycle_phase
    if phase == "scan":
        return ScoreDisplayMode.LIVE
    if phase == "execute":
        return ScoreDisplayMode.FROZEN
    if phase == "review_initial":
        # The initial review runs BEFORE objective execution.  With objective
        # work still open nothing has drained, so there is no transition to
        # announce -- reporting PHASE_TRANSITION here printed "Objective queue
        # complete" on a first-run screen listing eleven open issues.
        #
        # It must NOT be LIVE either.  LIVE also means "the queue is clear, a
        # scan is allowed", and `scan/preflight.py` takes its early return on
        # it: a mid-cycle scan in this phase regenerates issue IDs, re-clusters
        # the queue, clears plan_start_scores and prints "Queue cycle
        # complete!" with the whole backlog still open.  FROZEN is the honest
        # answer -- a seeded baseline, objective work outstanding, no scan.
        if breakdown.objective_backlog > 0:
            return ScoreDisplayMode.FROZEN
        return ScoreDisplayMode.PHASE_TRANSITION
    if breakdown.objective_backlog > 0:
        # A post-execution phase can still hold open objective work: the queue
        # has not drained, so keep the score frozen instead of announcing a
        # completion that has not happened.
        return ScoreDisplayMode.FROZEN
    if phase in {"review", "assessment", "workflow", "triage"}:
        return ScoreDisplayMode.PHASE_TRANSITION
    if breakdown.objective_actionable > 0:
        return ScoreDisplayMode.FROZEN
    if breakdown.queue_total > 0:
        return ScoreDisplayMode.PHASE_TRANSITION
    return ScoreDisplayMode.LIVE


def plan_aware_queue_breakdown(
    state: dict,
    plan: dict | None = None,
    *,
    context: QueueContext | None = None,
    focus: str | None = None,
) -> QueueBreakdown:
    """Build a full :class:`QueueBreakdown` from a single ``build_work_queue`` call.

    When *context* is provided, its ``plan`` and ``policy`` are forwarded to
    ``build_work_queue`` so the counts agree with the caller's resolution.

    *focus* is the cluster whose members the caller is about to render (``next``
    resolves it with :func:`~amussis.app.commands.next.flow_helpers.resolve_cluster_focus`).
    It only affects the display numbers (``display_total`` /
    ``display_plan_ordered``); ``queue_total`` and the lifecycle counts stay
    whole-queue, so gating cannot be fooled by a drained focused cluster.
    """
    effective_plan = context.plan if context is not None else plan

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
            context=context,
        ),
    )

    # Collapse clusters for display-level counting
    items = result.get("items", [])
    snapshot = (
        context.snapshot
        if context is not None
        else queue_context(state, plan=effective_plan).snapshot
    )
    # Always use the snapshot-derived display phase (short names: review,
    # assessment, workflow, triage, execute, scan).  Persisted mode is now
    # only "plan"/"execute" and is not useful for display gating.
    lifecycle_phase = snapshot.phase
    # ``queue_total`` counts display units: a cluster is one entry, never its
    # member count. The uncollapsed list is kept because the focused view
    # (below) filters members, and a cluster meta-item has no members to match.
    canonical_items = items
    if effective_plan and not effective_plan.get("active_cluster"):
        items = collapse_clusters(items, effective_plan)

    queue_total = len(items)

    # Count subjective and workflow items in the queue.
    # Collapsed clusters whose members are all subjective count as subjective.
    subjective = sum(
        1 for item in items
        if is_subjective_queue_item(item)
    )
    workflow = sum(
        1 for item in items
        if item.get("kind") in ("workflow_stage", "workflow_action")
    )

    # Plan-derived counts
    plan_ordered = 0
    stale_plan_ordered = 0
    skipped = 0
    if effective_plan:
        skipped = len(coerce_mapping(effective_plan.get("skipped")))
        plan_ordered = plan_ordered_in_queue(items, effective_plan)
        # stale_plan_ordered captures dead queue_order entries so the summary
        # does not imply they are still blocking the live queue.
        queue_order = coerce_sequence(effective_plan.get("queue_order"))
        skipped_ids = set(coerce_mapping(effective_plan.get("skipped")).keys())
        current_item_ids = _snapshot_item_ids(snapshot)
        if current_item_ids is not None:
            stale_plan_ordered = sum(
                1 for fid in queue_order
                if fid not in skipped_ids and fid not in current_item_ids
            )

    # Display view: the population ``next`` renders for the focused cluster.
    # A focus the plan does not carry is stale persisted input (status passes
    # ``active_cluster`` raw); it must not shrink the headline to zero.
    focus_queue_total: int | None = None
    focus_plan_ordered = 0
    if effective_plan and focus and cluster_exists(effective_plan, focus):
        focused = filter_cluster_focus(canonical_items, effective_plan, focus)
        focus_queue_total = len(focused)
        focus_plan_ordered = plan_ordered_in_queue(focused, effective_plan)

    # Objective work still in scope, independent of the phase.  Counted from
    # state with the same scope/suppression predicate the status screen uses for
    # "open (in-scope)", NOT from ``snapshot.objective_in_scope_count``: the
    # snapshot drops low-confidence and zone-downgraded findings, so eleven open
    # low-confidence smell findings in a test file read as a drained objective
    # queue and the completion banner printed above "open (in-scope): 11".
    all_issues = work_items_of(state) or coerce_mapping(state.get("issues"))
    objective_backlog = objective_backlog_count(
        all_issues,
        scan_path_of(state),
        skipped_ids=set(coerce_mapping((effective_plan or {}).get("skipped")).keys()),
    )

    # Focus cluster info.  ``active_cluster`` is persisted input: a plan can name
    # a cluster it no longer carries (the cluster was deleted, or the plan was
    # hand-edited).  That used to render ``Focus: `c0` — 0/0 items remaining``,
    # a claim about a cluster that does not exist, so the focus is only honoured
    # when the cluster actually has members.
    focus_cluster = None
    focus_cluster_count = 0
    focus_cluster_total = 0
    if effective_plan:
        active = effective_plan.get("active_cluster")
        if active:
            cluster_data = coerce_mapping(coerce_mapping(effective_plan.get("clusters")).get(active))
            cluster_member_ids = set(coerce_sequence(cluster_data.get("issue_ids")))
            if cluster_member_ids:
                focus_cluster = active
                focus_cluster_total = len(cluster_member_ids)
                open_issues = {
                    fid
                    for fid, f in all_issues.items()
                    if f.get("status") == "open"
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


def get_plan_start_strict(plan: dict | None) -> float | None:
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
    raw = plan.get("plan_start_scores")
    if not isinstance(raw, dict):
        return None
    if raw.get("reset"):
        # ``{"reset": True}`` means "seed real scores on the next scan"
        # (``engine/_plan/operations/lifecycle.py``); it is not a baseline.
        # ``is_mid_cycle`` and the sync pipeline already read it that way.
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
        # The block above already printed the live score and its delta; the
        # plain "score will not update" line contradicted that number. State
        # what actually freezes: the final measurement happens at the scan
        # after the queue clears.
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
    state: dict,
    prev,
    plan: dict | None,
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
        print_frozen_score_with_queue_context(
            breakdown,
            frozen_strict=frozen_strict,
            live_score=measured_score_snapshot(state).strict,
        )
        return

    # LIVE or PHASE_TRANSITION: show current scores
    score_update_mod = load_score_update_module()
    score_update_mod.print_score_update(state, prev)

    if mode is ScoreDisplayMode.PHASE_TRANSITION:
        print_objective_drained_banner(frozen_strict, breakdown.queue_total, breakdown)


def show_score_with_plan_context(state: dict, prev) -> None:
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
