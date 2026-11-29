"""Post-scan plan workflow nudge.

Dependency-light module that only imports plan/queue helpers — avoids
the import cycle that previously forced function-level imports in scan.py.
"""

from __future__ import annotations

import logging

from amussis.app.commands.helpers.queue_progress import (
    ScoreDisplayMode,
    get_plan_start_strict,
    plan_aware_queue_breakdown,
    score_display_mode,
)
from amussis.base.exception_sets import PLAN_LOAD_EXCEPTIONS
from amussis.base.output.terminal import colorize, safe_display
from amussis.engine.plan_state import load_plan
from amussis.intelligence.narrative.served_queue import subjective_review_head

_logger = logging.getLogger(__name__)


def print_plan_workflow_nudge(state: dict) -> None:
    """Print a queue-count reminder when plan-start scores exist."""
    try:
        plan = load_plan()
        plan_start_strict = get_plan_start_strict(plan)
        if plan_start_strict is None:
            return
        breakdown = plan_aware_queue_breakdown(state, plan)
        mode = score_display_mode(breakdown, plan_start_strict)
    except PLAN_LOAD_EXCEPTIONS:
        _logger.debug("plan workflow nudge skipped", exc_info=True)
        return

    if mode is not ScoreDisplayMode.FROZEN:
        return
    # The count must be the fact that keeps the score frozen.  FROZEN can now be
    # decided from the phase-independent objective backlog, and
    # ``objective_actionable`` is deliberately zero outside the execute phase --
    # reading it here printed "Workflow: 0 queue items." directly beside "Score
    # is frozen until the queue is clear".
    remaining = breakdown.objective_backlog
    noun = "item" if remaining == 1 else "items"
    count = f"{remaining} objective {noun} remaining. " if remaining > 0 else ""
    # "Score is frozen until the objective queue is clear" is true here, but
    # the next sentence must not promise that `next` begins with that objective
    # work: on a fresh boundary the queue serves the initial subjective review
    # first.  Name the served head so the reminder and `next` agree.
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
