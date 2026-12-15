"""Frozen plan-start score readings and their queue-context display."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from amussis.app.commands.helpers.queue_progress_render import (
    format_plan_delta,
    format_queue_block,
)
from amussis.base.coercions import coerce_percent
from amussis.base.output.terminal import colorize

if TYPE_CHECKING:
    from amussis.app.commands.helpers.queue_progress import QueueBreakdown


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


def plan_scores_qualification(raw: object) -> str | None:
    """Scope qualification stamped into a frozen ``plan_start_scores`` dict.

    Seeding stamps ``partial_scope``/``scope_qualification`` when the
    baseline was measured on incomplete potentials. Baselines seeded before
    that stamp carry no keys and read as unqualified — there is nothing in
    the dict to reconstruct the basis from.
    """
    if not isinstance(raw, dict) or raw.get("reset"):
        return None
    qualification = raw.get("scope_qualification")
    if isinstance(qualification, str) and qualification.strip():
        return qualification.strip()
    if raw.get("partial_scope") is True:
        return "measured on incomplete potentials"
    return None


def plan_start_qualification(plan: Mapping[str, Any] | None) -> str | None:
    """Qualification of the frozen baseline in *plan*, or None when full."""
    if not plan:
        return None
    return plan_scores_qualification(plan.get("plan_start_scores"))


def print_frozen_score_with_queue_context(
    breakdown: QueueBreakdown,
    *,
    frozen_strict: float,
    live_score: float | None = None,
    frozen_qualification: str | None = None,
) -> None:
    """Show frozen plan-start score + queue progress.

    Only call from a ``ScoreDisplayMode.FROZEN`` path — assumes objective
    work remains in the queue.
    """
    block = format_queue_block(
        breakdown,
        frozen_score=frozen_strict,
        live_score=live_score,
        frozen_qualification=frozen_qualification,
    )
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
    *,
    frozen_qualification: str | None = None,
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
    qualification_suffix = (
        f" (partial-scope baseline: {frozen_qualification})" if frozen_qualification else ""
    )
    print(colorize(
        f"\n  Objective queue complete (plan-start was {frozen_strict:.1f}{qualification_suffix})."
        f" {remaining} {kind_desc} {noun} {verb}.",
        "cyan",
    ))
    print(colorize(
        "  Run `amussis next` for remaining work,"
        " then `amussis scan` to finalize.",
        "dim",
    ))


__all__ = [
    "get_plan_start_strict",
    "plan_scores_qualification",
    "plan_start_qualification",
    "print_frozen_score_with_queue_context",
    "print_objective_drained_banner",
]
