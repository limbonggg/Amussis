"""Dimension-table helpers for status rendering."""

from __future__ import annotations

from amussis.app.commands.scan.reporting.presentation import dimension_bar
from amussis.base.coercions import coerce_mapping, coerce_percent
from amussis.base.config import DEFAULT_TARGET_STRICT_SCORE
from amussis.base.output.terminal import (
    colorize,
    format_count_cell,
    format_percent_cell,
    safe_display,
)
from amussis.base.registry import dimension_action_type
from amussis.engine._scoring.policy.core import DIMENSIONS
from amussis.engine._state.schema import work_items_of
from amussis.engine.planning.scorecard_projection import (
    scorecard_subjective_entries,
)


def scorecard_subjective_entries_for_status(state: dict, dim_scores: dict) -> list[dict]:
    """Return subjective entries aligned to scorecard labels and ordering."""
    return scorecard_subjective_entries(
        state,
        dim_scores=dim_scores,
    )


def find_lowest_dimension(
    dim_scores: dict,
    scorecard_subjective: list[dict],
) -> str | None:
    """Return the dimension name with the lowest strict score.

    A dimension whose stored score is unreadable cannot be ranked: it is skipped
    rather than crashing the comparison or being treated as perfect. When
    nothing is rankable there is no lowest dimension.
    """
    lowest_name = None
    lowest_score = 101.0
    for dim in DIMENSIONS:
        ds = dim_scores.get(dim.name)
        if not isinstance(ds, dict) or not ds:
            continue
        strict_val = coerce_percent(ds.get("strict", ds.get("score")))
        if strict_val is None:
            continue
        if strict_val < lowest_score:
            lowest_score = strict_val
            lowest_name = dim.name
    for entry in scorecard_subjective:
        strict_val = coerce_percent(entry.get("strict", entry.get("score")))
        if strict_val is None:
            continue
        if strict_val < lowest_score:
            lowest_score = strict_val
            lowest_name = entry.get("name")
    return lowest_name


def open_review_issue_counts(state: dict) -> dict[str, int]:
    """Count open review issues grouped by subjective dimension key."""
    issues = (work_items_of(state) or coerce_mapping(state.get("issues")))
    if not isinstance(issues, dict):
        return {}

    counts: dict[str, int] = {}
    for issue in issues.values():
        if not isinstance(issue, dict):
            continue
        if issue.get("status") != "open" or issue.get("detector") != "review":
            continue
        detail = coerce_mapping(issue.get("detail"))
        dimension = ""
        if isinstance(detail, dict):
            dimension = str(detail.get("dimension", "")).strip()
        if not dimension:
            dimension = str(issue.get("dimension", "")).strip()
        if not dimension:
            continue
        counts[dimension] = counts.get(dimension, 0) + 1
    return counts


def render_objective_dimensions(
    dim_scores: dict,
    *,
    lowest_name: str | None,
    bar_len: int,
    state: dict | None = None,
) -> None:
    """Print rows for objective (detector-based) dimensions."""
    for dim in DIMENSIONS:
        ds = dim_scores.get(dim.name)
        if not isinstance(ds, dict) or not ds:
            continue
        score_val = coerce_percent(ds.get("score"))
        # Absent ``strict`` falls back to the health score (the stored
        # convention); a present-but-corrupt one does not, so the strict column
        # never prints the other channel's number.
        strict_val = coerce_percent(ds.get("strict", score_val))
        bar = dimension_bar(0.0 if score_val is None else score_val, colorize_fn=colorize, bar_len=bar_len)
        focus = colorize(" ←", "yellow") if dim.name == lowest_name else "  "
        # "0 checks" would claim the dimension was measured and empty; an
        # unreadable count says ``n/a`` instead.
        checks_str = format_count_cell(ds.get("checks"), width=7)
        action = dimension_action_type(dim.name, state=state)
        print(
            f"  {dim.name:<22} {checks_str}  {format_percent_cell(score_val, width=6)}  {format_percent_cell(strict_val, width=6)}  {bar}  T{dim.tier}  {action}{focus}"
        )


def render_subjective_dimensions(
    scorecard_subjective: list[dict],
    *,
    lowest_name: str | None,
    bar_len: int,
    review_issue_counts: dict[str, int],
) -> None:
    """Print rows for subjective (review-based) dimensions."""
    if not scorecard_subjective:
        return
    print(
        colorize(
            "  ── Subjective Measures (matches scorecard.png) ──────────────────────",
            "dim",
        )
    )
    for entry in scorecard_subjective:
        # The name comes from a repository-controlled ``dimension_scores`` key:
        # sanitise only the cell, keeping the raw spelling for the focus test.
        raw_name = str(entry.get("name", "Unknown"))
        name = safe_display(raw_name)
        score_val = coerce_percent(entry.get("score"))
        strict_val = coerce_percent(entry.get("strict", score_val))
        tier = 4

        bar = dimension_bar(
            0.0 if score_val is None else score_val,
            colorize_fn=colorize,
            bar_len=bar_len,
        )
        focus = colorize(" ←", "yellow") if raw_name == lowest_name else "  "
        checks_str = f"{'—':>7}"
        stale_tag = colorize(" [stale]", "yellow") if entry.get("stale") else ""
        placeholder_tag = (
            colorize(" [unassessed]", "yellow") if entry.get("placeholder") else ""
        )
        dim_key = str(entry.get("dimension_key", "")).strip()
        cli_keys = [
            str(key).strip()
            for key in entry.get("cli_keys", [])
            if isinstance(key, str) and str(key).strip()
        ]
        if dim_key:
            issue_count = int(review_issue_counts.get(dim_key, 0))
        elif cli_keys:
            issue_count = int(sum(review_issue_counts.get(key, 0) for key in cli_keys))
        else:
            issue_count = 0
        issue_style = (
            "yellow"
            if strict_val is not None
            and strict_val < DEFAULT_TARGET_STRICT_SCORE
            and issue_count == 0
            else "dim"
        )
        issue_tag = colorize(f" [open issues: {issue_count}]", issue_style)
        print(
            f"  {name:<22} {checks_str}  {format_percent_cell(score_val, width=6)}  {format_percent_cell(strict_val, width=6)}  {bar}  T{tier}  {'review'}{focus}{stale_tag}"
            f"{placeholder_tag}{issue_tag}"
        )


__all__ = [
    "find_lowest_dimension",
    "open_review_issue_counts",
    "render_objective_dimensions",
    "render_subjective_dimensions",
    "scorecard_subjective_entries_for_status",
]
