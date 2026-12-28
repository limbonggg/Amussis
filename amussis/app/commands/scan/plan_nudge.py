"""Post-scan plan workflow nudge.

Dependency-light module that only imports plan/queue helpers — avoids
the import cycle that previously forced function-level imports in scan.py.
"""

from __future__ import annotations

import logging

from amussis.app.commands.helpers.queue_progress import (
    QueueBreakdown,
    ScoreDisplayMode,
    get_plan_start_strict,
    plan_aware_queue_breakdown,
    score_display_mode,
)
from amussis.base.exception_sets import PLAN_LOAD_EXCEPTIONS
from amussis.base.output.terminal import colorize, safe_display
from amussis.engine.plan_state import PlanModel, load_plan
from amussis.intelligence.narrative.served_queue import subjective_review_head

_logger = logging.getLogger(__name__)


def _frozen_plan_breakdown(
    state: dict,
) -> tuple[PlanModel | None, QueueBreakdown] | None:
    try:
        plan = load_plan()
        plan_start_strict = get_plan_start_strict(plan)
        if plan_start_strict is None:
            return None
        breakdown = plan_aware_queue_breakdown(state, plan)
        mode = score_display_mode(breakdown, plan_start_strict)
    except PLAN_LOAD_EXCEPTIONS:
        _logger.debug("plan workflow nudge skipped", exc_info=True)
        return None
    if mode is not ScoreDisplayMode.FROZEN:
        return None
    return plan, breakdown


def _objective_remaining_count(breakdown: QueueBreakdown) -> str:
    if breakdown.objective_actionable > 0:
        remaining = breakdown.objective_actionable
        noun = "item" if remaining == 1 else "items"
        backlog_only = breakdown.non_queued_objective_backlog
        if backlog_only > 0:
            return f"{remaining} objective {noun} remaining ({backlog_only} in backlog). "
        return f"{remaining} objective {noun} remaining. "
    remaining = breakdown.objective_backlog
    noun = "item" if remaining == 1 else "items"
    return f"{remaining} objective {noun} remaining. " if remaining > 0 else ""


def print_plan_workflow_nudge(state: dict) -> None:
    """Print a queue-count reminder when plan-start scores exist."""
    resolved = _frozen_plan_breakdown(state)
    if resolved is None:
        return
    plan, breakdown = resolved
    count = _objective_remaining_count(breakdown)
    review_head = subjective_review_head(state, plan)
    if review_head is not None:
        summary = safe_display(str(review_head.get("summary", "")), limit=0)
        print(
            colorize(
                f"  Workflow: {count}Score is frozen until the objective queue is"
                f" clear — `amussis next` starts with: {summary or 'subjective review'}.",
                "dim",
            )
        )
        return
    print(
        colorize(
            f"  Workflow: {count}Score is frozen until the objective queue is"
            " clear — use `amussis next` to begin.",
            "dim",
        )
    )
