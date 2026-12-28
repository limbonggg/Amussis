"""Headline computation for terminal display."""

from __future__ import annotations

from dataclasses import dataclass

from amussis.base.coercions import coerce_percent
from amussis.base.output.pluralize import pluralize
from amussis.base.output.terminal import safe_display
from amussis.base.rounding import display_score
from amussis.intelligence.narrative.types import (
    DebtAnalysis,
    DimensionAnalysis,
    DimensionEntry,
)

from ._constants import _history_strict
from .phase import stable_strict_streak


def _security_prefix(open_by_detector: dict | None) -> str:
    security_count = (open_by_detector or {}).get("security", 0)
    if security_count <= 0:
        return ""
    s = "s" if security_count != 1 else ""
    return (
        f"\u26a0 {security_count} security issue{s} — review before other cleanup. "
    )


def _review_suffix(open_by_detector: dict | None) -> str:
    review_count = (open_by_detector or {}).get("review", 0)
    if review_count <= 0:
        return ""
    s = "s" if review_count != 1 else ""
    uninvestigated = (open_by_detector or {}).get("review_uninvestigated", 0)
    if uninvestigated > 0:
        return (
            f" ({review_count} review work item{s} \u2014 run `amussis show review --status open`)"
        )
    return f" ({review_count} review work item{s} pending)"


def _with_temporality(parts: str, message: str | None) -> str | None:
    if message and message not in parts:
        parts = f"{parts} {message}"
    return parts or None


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
    security_prefix = _security_prefix(open_by_detector)
    review_suffix = _review_suffix(open_by_detector)

    headline = _compute_headline_inner(
        _HeadlineInnerContext(
            phase=phase,
            dimensions=dimensions,
            debt=debt,
            milestone=milestone,
            strict_score=obj_strict,
            overall_score=obj_score,
            stats=stats,
            history=history,
            scan_source=scan_source,
            open_dimension_count=open_dimension_count,
        )
    )

    if headline is None and not security_prefix and not review_suffix:
        return score_temporality_message or None
    parts = security_prefix + (headline or "") + review_suffix
    return _with_temporality(parts, score_temporality_message)


def _displayed_score(score: float | None) -> float | None:
    if score is None:
        return None
    return display_score(float(score))


def _first_scan_headline(stats: dict, open_dimension_count: int) -> str:
    open_count = stats.get("open", 0)
    if open_count and open_dimension_count > 0:
        return (
            f"First scan complete. {pluralize(open_count, 'open issue')}; "
            f"{pluralize(open_dimension_count, 'dimension')} affected."
        )
    return f"First scan complete. {pluralize(open_count, 'open issue')}."


def _regression_headline(history: list[dict]) -> str | None:
    prev = _history_strict(history[-2])
    curr = _history_strict(history[-1])
    if prev is None or curr is None:
        return None
    drop = round(prev - curr, 1)
    return (
        f"Score shifted {drop} pts — this is normal after structural changes. "
        f"Scan anytime mid-queue — findings refresh without breaking "
        f"your queue; the cycle boundary fires when the queue drains, "
        f"so the real trend shows."
    )


def _stagnation_dimension_headline(
    strict_score: float,
    stuck_scans: int,
    wontfix: int,
    dim: DimensionEntry,
) -> str:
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


def _stagnation_headline(
    strict_score: float,
    history: list[dict],
    debt: DebtAnalysis,
    dimensions: DimensionAnalysis,
) -> str:
    stuck_scans = stable_strict_streak(history)
    wontfix = debt.get("wontfix_count", 0)
    lowest_dims = dimensions.get("lowest_dimensions", [])
    if lowest_dims:
        return _stagnation_dimension_headline(
            strict_score, stuck_scans, wontfix, lowest_dims[0]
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


def _early_phase_headline(
    phase: str,
    strict_score: float | None,
    stats: dict,
    history: list[dict],
    debt: DebtAnalysis,
    dimensions: DimensionAnalysis,
    open_dimension_count: int,
) -> str | None:
    if phase == "first_scan":
        return _first_scan_headline(stats, open_dimension_count)
    if phase == "regression":
        return _regression_headline(history)
    if phase == "stagnation" and strict_score is not None:
        return _stagnation_headline(strict_score, history, debt, dimensions)
    return None


def _lever_headline(dimensions: DimensionAnalysis) -> str | None:
    lowest = dimensions.get("lowest_dimensions", [])
    if not lowest or lowest[0].get("impact", 0) <= 0:
        return None
    top = lowest[0]
    failing = top.get("failing")
    if failing is None:
        return f"{safe_display(top['name'])} is your biggest lever: +{top['impact']} pts"
    return (
        f"{safe_display(top['name'])} is your biggest lever: "
        f"{pluralize(failing, 'item')} → +{top['impact']} pts"
    )


def _debt_gap_headline(
    strict_score: float | None,
    overall_score: float | None,
    debt: DebtAnalysis,
) -> str | None:
    if debt.get("overall_gap", 0) <= 5.0:
        return None
    if strict_score is None or overall_score is None:
        return None
    gap = debt["overall_gap"]
    worst = debt.get("worst_dimension", "")
    return (
        f"Strict {strict_score:.1f} vs overall {overall_score:.1f} — "
        f"{gap} pts of wontfix debt, mostly in {safe_display(worst)}"
    )


def _middle_grind_headline(stats: dict, dimensions: DimensionAnalysis) -> str | None:
    open_count = stats.get("open", 0)
    lowest = dimensions.get("lowest_dimensions", [])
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
    return None


def _early_momentum_headline(strict_score: float, stats: dict) -> str:
    open_count = stats.get("open", 0)
    return (
        f"Score {strict_score:.1f}/100 with {pluralize(open_count, 'issue')} open. "
        "Keep the momentum going."
    )


def _late_phase_headline(
    phase: str,
    strict_score: float | None,
    stats: dict,
    dimensions: DimensionAnalysis,
) -> str | None:
    if phase == "maintenance" and strict_score is not None:
        return (
            f"Strict {strict_score:.1f}/100 — maintenance mode. Watch for regressions."
        )
    if phase == "middle_grind":
        return _middle_grind_headline(stats, dimensions)
    if phase == "early_momentum" and strict_score is not None:
        return _early_momentum_headline(strict_score, stats)
    return None


@dataclass(frozen=True)
class _HeadlineInnerContext:
    phase: str
    dimensions: DimensionAnalysis
    debt: DebtAnalysis
    milestone: str | None
    strict_score: float | None
    overall_score: float | None
    stats: dict
    history: list[dict]
    scan_source: str | None
    open_dimension_count: int


def _compute_headline_inner(context: _HeadlineInnerContext) -> str | None:
    """Compute the base headline (without security prefix)."""
    phase = context.phase
    dimensions = context.dimensions
    debt = context.debt
    milestone = context.milestone
    strict_score = context.strict_score
    overall_score = context.overall_score
    stats = context.stats
    history = context.history
    scan_source = context.scan_source
    open_dimension_count = context.open_dimension_count
    if scan_source == "plan_reconstruction":
        return "Scan metrics unavailable. Issue inventory reconstructed from saved plan."

    strict_score = _displayed_score(strict_score)
    overall_score = _displayed_score(overall_score)

    if milestone:
        return milestone

    result = _early_phase_headline(
        phase,
        strict_score,
        stats,
        history,
        debt,
        dimensions,
        open_dimension_count,
    )
    if result is not None:
        return result

    result = _lever_headline(dimensions)
    if result is not None:
        return result

    result = _debt_gap_headline(strict_score, overall_score, debt)
    if result is not None:
        return result

    return _late_phase_headline(phase, strict_score, stats, dimensions)
