"""Private helpers for focus and review rendering in ``render``."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .render import _FocusContext

from amussis.base.coercions import coerce_count, coerce_mapping
from amussis.base.output.terminal import colorize, safe_display
from amussis.state_scoring import compute_score_impact


def _detector_impact_candidate(
    detector: str,
    *,
    dim_payload: dict[str, Any],
    scoring_view: dict[str, Any],
    potentials: dict[str, Any],
    score_key: str,
) -> tuple[float, int] | None:
    failing = coerce_count(coerce_mapping(dim_payload.get(detector)).get("failing"))
    if failing is None or failing <= 0:
        return None
    candidate = compute_score_impact(
        scoring_view,
        potentials,
        detector,
        failing,
        score_key=score_key,
    )
    if candidate <= 0:
        return None
    return candidate, failing


def _is_better_impact(
    candidate: float,
    current_best: float,
    detector: str,
    best_detector: str | None,
) -> bool:
    return candidate > current_best or (
        candidate == current_best
        and (best_detector is None or detector < best_detector)
    )


def _print_subjective_focus(lowest_name: str, focus_score: float) -> None:
    print(
        colorize(
            f"  Focus: {safe_display(lowest_name, limit=0)} ({focus_score:.1f}%) — re-review to improve",
            "cyan",
        )
    )
    print()


def _focus_view_suffix(context: _FocusContext) -> str:
    if not context.mixed_counts:
        return ""
    return " (strict view)" if context.mode == "strict" else " (health view)"


def _narrower_impact(
    context: _FocusContext,
    impact_detector: str | None,
    impact_count: int | None,
) -> tuple[str, int] | None:
    if impact_detector is None or impact_count is None:
        return None
    if impact_count == context.failing:
        return None
    return impact_detector, impact_count


def _focus_detail_text(
    context: _FocusContext,
    *,
    impact_detector: str | None,
    impact_count: int | None,
) -> str:
    view_str = _focus_view_suffix(context)
    if context.failing is None:
        return "fix the failures the strict view counts"
    narrower = _narrower_impact(context, impact_detector, impact_count)
    if narrower is None:
        return f"fix {context.failing} items{view_str}"
    detector, count = narrower
    noun = "issue" if count == 1 else "issues"
    return (
        f"fix {count} {detector} {noun} of {context.failing}"
        f"{view_str}"
    )


def _focus_impact_suffix(impact: float | None) -> str:
    if impact is not None and impact > 0:
        return f" for +{impact:.1f} pts"
    return ""


