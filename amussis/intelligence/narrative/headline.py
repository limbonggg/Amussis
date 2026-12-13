"""Headline computation for terminal display."""

from __future__ import annotations

from amussis.base.coercions import coerce_percent
from amussis.base.output.pluralize import pluralize
from amussis.base.output.terminal import safe_display
from amussis.base.rounding import display_score
from amussis.intelligence.narrative.types import DebtAnalysis, DimensionAnalysis

from ._constants import _history_strict
from .phase import stable_strict_streak


def compute_headline(
    phase: str,
    dimensions: DimensionAnalysis,
    debt: DebtAnalysis,
    milestone: str | None,
    diff: dict | None,
    obj_strict: float | None,
    obj_score: float | None,
    stats: dict,
    history: list[dict],
    open_by_detector: dict | None = None,
    scan_source: str | None = None,
    *,
    open_dimension_count: int = 0,
    score_temporality_message: str | None = None,
) -> str | None:
    """Compute one computed sentence for terminal display."""
    security_count = (open_by_detector or {}).get("security", 0)
    security_prefix = ""
    if security_count > 0:
        s = "s" if security_count != 1 else ""
        security_prefix = f"\u26a0 {security_count} security issue{s} — review before other cleanup. "

    review_count = (open_by_detector or {}).get("review", 0)
    review_suffix = ""
    if review_count > 0:
        s = "s" if review_count != 1 else ""
        uninvestigated = (open_by_detector or {}).get("review_uninvestigated", 0)
        if uninvestigated > 0:
            review_suffix = (
                f" ({review_count} review work item{s} \u2014 run `amussis show review --status open`)"
            )
        else:
            review_suffix = f" ({review_count} review work item{s} pending)"

    headline = _compute_headline_inner(
        phase=phase,
        dimensions=dimensions,
        debt=debt,
        milestone=milestone,
        diff=diff,
        strict_score=obj_strict,
        overall_score=obj_score,
        stats=stats,
        history=history,
        scan_source=scan_source,
        open_dimension_count=open_dimension_count,
    )

    if headline is None and not security_prefix and not review_suffix:
        if score_temporality_message:
            return score_temporality_message
        return None
    parts = security_prefix + (headline or "") + review_suffix
    if score_temporality_message and score_temporality_message not in parts:
        parts = f"{parts} {score_temporality_message}"
    return parts or None

def _compute_headline_inner(
    phase: str,
    dimensions: DimensionAnalysis,
    debt: DebtAnalysis,
    milestone: str | None,
    diff: dict | None,
    strict_score: float | None,
    overall_score: float | None,
    stats: dict,
    history: list[dict],
    *,
    scan_source: str | None = None,
    open_dimension_count: int = 0,
) -> str | None:
    """Compute the base headline (without security prefix)."""
    if scan_source == "plan_reconstruction":
        return "Scan metrics unavailable. Issue inventory reconstructed from saved plan."

    if strict_score is not None:
        strict_score = display_score(float(strict_score))
    if overall_score is not None:
        overall_score = display_score(float(overall_score))

    if milestone:
        return milestone

    if phase == "first_scan":
        open_count = stats.get("open", 0)
        if open_count and open_dimension_count > 0:
            return (
                f"First scan complete. {pluralize(open_count, 'open issue')}; "
                f"{pluralize(open_dimension_count, 'dimension')} affected."
            )
        return f"First scan complete. {pluralize(open_count, 'open issue')}."

    if phase == "regression":
        prev = _history_strict(history[-2])
        curr = _history_strict(history[-1])
        if prev is not None and curr is not None:
            drop = round(prev - curr, 1)
            return (
                f"Score shifted {drop} pts — this is normal after structural changes. "
                f"Finish the queue first — don't rescan mid-queue; use "
                f"`amussis scan --measure-only` for mid-queue proof and run a "
                f"full `amussis scan` after the queue drains to see the real trend."
            )

    if phase == "stagnation":
        if strict_score is not None:
            stuck_scans = stable_strict_streak(history)
            wontfix = debt.get("wontfix_count", 0)
            lowest_dims = dimensions.get("lowest_dimensions", [])
            if lowest_dims:
                dim = lowest_dims[0]
                dim_strict = coerce_percent(dim.get("strict"))
                dim_cell = "n/a" if dim_strict is None else f"{display_score(dim_strict):.1f}%"
                if wontfix > 0:
                    return (
                        f"Score plateaued at {strict_score:.1f} for {stuck_scans} scans. "
                        f"{safe_display(dim['name'])} ({dim_cell}) is where the breakthrough is. "
                        f"{pluralize(wontfix, 'wontfix item')} may also be worth revisiting."
                    )
                return (
                    f"Score plateaued at {strict_score:.1f} for {stuck_scans} scans. "
                    f"{safe_display(dim['name'])} ({dim_cell}) is where the breakthrough is."
                )
            if wontfix > 0:
                return (
                    f"Score plateaued at {strict_score:.1f} for {stuck_scans} scans. "
                    f"{pluralize(wontfix, 'wontfix item')} — revisit?"
                )
            return (
                f"Score plateaued at {strict_score:.1f} for {stuck_scans} scans. "
                f"Try tackling a different dimension."
            )

    lowest = dimensions.get("lowest_dimensions", [])
    if lowest and lowest[0].get("impact", 0) > 0:
        top = lowest[0]
        failing = top.get("failing")
        if failing is None:
            return f"{safe_display(top['name'])} is your biggest lever: +{top['impact']} pts"
        return (
            f"{safe_display(top['name'])} is your biggest lever: "
            f"{pluralize(failing, 'item')} → +{top['impact']} pts"
        )

    if debt.get("overall_gap", 0) > 5.0:
        gap = debt["overall_gap"]
        worst = debt.get("worst_dimension", "")
        if strict_score is not None and overall_score is not None:
            return (
                f"Strict {strict_score:.1f} vs overall {overall_score:.1f} — "
                f"{gap} pts of wontfix debt, mostly in {safe_display(worst)}"
            )

    if phase == "maintenance" and strict_score is not None:
        return (
            f"Strict {strict_score:.1f}/100 — maintenance mode. Watch for regressions."
        )

    if phase == "middle_grind":
        open_count = stats.get("open", 0)
        if lowest:
            top = lowest[0]
            return (
                f"{pluralize(open_count, 'issue')} open. "
                f"{safe_display(top['name'])} ({top['strict']}%) "
                f"needs attention — run `amussis next` to start."
            )
        if open_count > 0:
            return (
                f"{pluralize(open_count, 'issue')} open. "
                "Run `amussis next` for the highest-priority item."
            )

    if phase == "early_momentum" and strict_score is not None:
        open_count = stats.get("open", 0)
        return (
            f"Score {strict_score:.1f}/100 with {pluralize(open_count, 'issue')} open. "
            "Keep the momentum going."
        )

    return None
