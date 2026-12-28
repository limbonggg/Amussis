"""Presentation and work-item helpers for the strategize stage."""

from __future__ import annotations

from amussis.base.enums import Status
from amussis.base.output.terminal import colorize, safe_display
from amussis.state_io import utc_now

from ..display.primitives import print_cascade_clear_feedback

_PRIORITY_TO_TIER = {"critical": 1, "high": 2, "medium": 3}


def _focus_dimension_names(briefing: dict, *, limit: int = 0) -> list[str]:
    """Extract focus dimension names from a briefing dict."""
    names = [
        name
        for entry in briefing.get("focus_dimensions", [])
        if isinstance(entry, dict) and (name := str(entry.get("name", "")).strip())
    ]
    return names[:limit] if limit else names


def _strategic_work_item(entry: dict) -> dict:
    dimensions = entry["dimensions_affected"]
    return {
        "status": Status.OPEN,
        "detector": "strategy",
        "tier": _PRIORITY_TO_TIER.get(entry["priority"], 3),
        "priority": entry["priority"],
        "summary": entry["summary"],
        "recommendation": entry["recommendation"],
        "dimensions_affected": dimensions,
        "detail": {
            "dimension": dimensions[0] if dimensions else "unknown",
            "recommendation": entry["recommendation"],
            "source": "strategist",
        },
        "created_at": utc_now(),
    }


def _reconcile_trend(
    briefing: dict, key: str, computed: str, replaced: list[str]
) -> None:
    briefing_value = briefing.get(key, "stable")
    if briefing_value == computed:
        return
    print(
        colorize(
            f"  WARNING: Briefing {key} '{briefing_value}' disagrees with "
            f"computed trend '{computed}'. Overriding with computed value.",
            "yellow",
        )
    )
    replaced.append(f"{key} '{briefing_value}' replaced with computed '{computed}'")
    briefing[key] = computed


def _reconcile_trends(briefing: dict, strategist_input) -> list[str]:
    replaced: list[str] = []
    _reconcile_trend(
        briefing, "score_trend", strategist_input.score_trajectory.trend, replaced
    )
    _reconcile_trend(
        briefing, "debt_trend", strategist_input.debt_trajectory.trend, replaced
    )
    return replaced


def _render_trend_overrides(replaced_trends: list[str]) -> None:
    for replaced in replaced_trends:
        print(
            colorize(
                f"  Trend override: your value was replaced — {replaced}.", "yellow"
            )
        )


def _render_trend_lines(briefing: dict) -> None:
    print(colorize(f"  Score trend: {briefing.get('score_trend', 'stable')}", "dim"))
    print(colorize(f"  Debt trend: {briefing.get('debt_trend', 'stable')}", "dim"))


def _render_focus_dimensions(briefing: dict) -> None:
    focus_names = _focus_dimension_names(briefing, limit=5)
    if not focus_names:
        return
    focus_display = ", ".join(safe_display(name, limit=0) for name in focus_names)
    print(colorize(f"  Focus dimensions: {focus_display}", "dim"))


def _render_stage_summary(
    commit,
    briefing: dict,
    replaced_trends: list[str],
    is_reuse: bool,
) -> list:
    print(colorize("  Strategize stage recorded.", "green"))
    _render_trend_overrides(replaced_trends)
    _render_trend_lines(briefing)
    _render_focus_dimensions(briefing)
    anti_patterns = briefing.get("anti_patterns", []) or []
    if anti_patterns:
        print(colorize(f"  Anti-patterns flagged: {len(anti_patterns)}", "yellow"))
    if is_reuse:
        print(colorize("  Strategist briefing preserved (no changes).", "dim"))
    if commit.cleared:
        print_cascade_clear_feedback(
            commit.cleared, commit.plan["epic_triage_meta"]["triage_stages"]
        )
    return anti_patterns


def _render_created_strategic_issues(commit, strategic_issues: list[dict]) -> None:
    if not commit.created:
        return
    print(colorize(f"  Strategic issues created: {commit.created}", "green"))
    for si in strategic_issues:
        print(
            colorize(
                f"    strategy::{safe_display(si['identifier'], limit=0)} "
                f"[{safe_display(si['priority'], limit=0)}] — "
                f"{safe_display(si['summary'], limit=0)}",
                "dim",
            )
        )


def _render_rework_warning(strategist_input, anti_patterns: list) -> None:
    if not strategist_input.rework_loops or anti_patterns:
        return
    dims = ", ".join(
        safe_display(loop.dimension, limit=0)
        for loop in strategist_input.rework_loops[:3]
    )
    print(
        colorize(
            f"  Warning: data shows rework loops ({dims}) but briefing has no anti_patterns.",
            "yellow",
        )
    )


def _render_strategize_result(
    *,
    commit,
    briefing: dict,
    strategist_input,
    strategic_issues: list[dict],
    replaced_trends: list[str],
    is_reuse: bool,
) -> None:
    anti_patterns = _render_stage_summary(
        commit, briefing, replaced_trends, is_reuse
    )
    _render_created_strategic_issues(commit, strategic_issues)
    _render_rework_warning(strategist_input, anti_patterns)
