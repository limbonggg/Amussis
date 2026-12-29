"""Dimension-table helpers for status rendering."""

from __future__ import annotations

from amussis.app.output.presentation import dimension_bar
from amussis.base.coercions import coerce_mapping, coerce_percent
from amussis.base.config import DEFAULT_TARGET_STRICT_SCORE
from amussis.base.enums import Status
from amussis.base.output.terminal import (
    colorize,
    format_count_cell,
    format_percent_cell,
    safe_display,
)
from amussis.base.registry import dimension_action_type
from amussis.state_scoring import DIMENSIONS
from amussis.state_io import work_items_of
from amussis.engine.scorecard.projection import (
    scorecard_subjective_entries,
)


def scorecard_subjective_entries_for_status(state: dict, dim_scores: dict) -> list[dict]:
    """Return subjective entries aligned to scorecard labels and ordering."""
    return scorecard_subjective_entries(
        state,
        dim_scores=dim_scores,
    )


def _objective_strict_score(dim_scores: dict, name: str) -> float | None:
    ds = dim_scores.get(name)
    if not isinstance(ds, dict) or not ds:
        return None
    return coerce_percent(ds.get("strict", ds.get("score")))


def _subjective_strict_score(entry: dict) -> float | None:
    return coerce_percent(entry.get("strict", entry.get("score")))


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
        strict_val = _objective_strict_score(dim_scores, dim.name)
        if strict_val is None:
            continue
        if strict_val < lowest_score:
            lowest_score = strict_val
            lowest_name = dim.name
    for entry in scorecard_subjective:
        strict_val = _subjective_strict_score(entry)
        if strict_val is None:
            continue
        if strict_val < lowest_score:
            lowest_score = strict_val
            lowest_name = entry.get("name")
    return lowest_name


def _open_review_dimension(issue: object) -> str | None:
    if not isinstance(issue, dict):
        return None
    if issue.get("status") != Status.OPEN or issue.get("detector") != "review":
        return None
    detail = coerce_mapping(issue.get("detail"))
    if isinstance(detail, dict):
        dimension = str(detail.get("dimension", "")).strip()
        if dimension:
            return dimension
    return str(issue.get("dimension", "")).strip() or None


def open_review_issue_counts(state: dict) -> dict[str, int]:
    """Count open review issues grouped by subjective dimension key."""
    issues: object = (work_items_of(state) or coerce_mapping(state.get("issues")))
    if not isinstance(issues, dict):
        return {}

    counts: dict[str, int] = {}
    for issue in issues.values():
        dimension = _open_review_dimension(issue)
        if not dimension:
            continue
        counts[dimension] = counts.get(dimension, 0) + 1
    return counts


def _is_displayable_scope(scope: object) -> bool:
    return (
        isinstance(scope, str)
        and bool(scope)
        and scope not in ("unknown", "project")
    )


def _partial_scope_tag(ds: dict) -> str:
    if not ds.get("partial_scope"):
        return ""
    raw_scopes = ds.get("partial_scopes")
    scope_iterable = raw_scopes if isinstance(raw_scopes, (list, tuple)) else ()
    scopes = [str(scope) for scope in scope_iterable if _is_displayable_scope(scope)]
    if not scopes:
        return colorize("  [incomplete measurement]", "yellow")
    joined = ", ".join(safe_display(s, limit=0) for s in scopes)
    return colorize(f"  [partial scope: {joined}]", "yellow")


def _print_objective_dimension(
    dim,
    ds: dict,
    *,
    lowest_name: str | None,
    bar_len: int,
    state: dict | None,
) -> None:
    score_val = coerce_percent(ds.get("score"))
    strict_val = coerce_percent(ds.get("strict", score_val))
    bar = dimension_bar(
        0.0 if score_val is None else score_val,
        colorize_fn=colorize,
        bar_len=bar_len,
    )
    focus = colorize(" ←", "yellow") if dim.name == lowest_name else "  "
    checks_str = format_count_cell(ds.get("checks"), width=7)
    action = dimension_action_type(dim.name, state=state)
    partial_tag = _partial_scope_tag(ds)
    print(
        f"  {dim.name:<22} {checks_str}  {format_percent_cell(score_val, width=6)}  {format_percent_cell(strict_val, width=6)}  {bar}  T{dim.tier}  {action}{focus}{partial_tag}"
    )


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
        _print_objective_dimension(
            dim,
            ds,
            lowest_name=lowest_name,
            bar_len=bar_len,
            state=state,
        )


def _subjective_cli_keys(entry: dict) -> list[str]:
    return [
        str(key).strip()
        for key in entry.get("cli_keys", [])
        if isinstance(key, str) and str(key).strip()
    ]


def _subjective_issue_count(entry: dict, review_issue_counts: dict[str, int]) -> int:
    dim_key = str(entry.get("dimension_key", "")).strip()
    if dim_key:
        return int(review_issue_counts.get(dim_key, 0))
    cli_keys = _subjective_cli_keys(entry)
    if cli_keys:
        return int(sum(review_issue_counts.get(key, 0) for key in cli_keys))
    return 0


def _subjective_issue_style(strict_val: float | None, issue_count: int) -> str:
    if (
        strict_val is not None
        and strict_val < DEFAULT_TARGET_STRICT_SCORE
        and issue_count == 0
    ):
        return "yellow"
    return "dim"


def _print_subjective_dimension(
    entry: dict,
    *,
    lowest_name: str | None,
    bar_len: int,
    review_issue_counts: dict[str, int],
) -> None:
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
    issue_count = _subjective_issue_count(entry, review_issue_counts)
    issue_style = _subjective_issue_style(strict_val, issue_count)
    issue_tag = colorize(f" [open issues: {issue_count}]", issue_style)
    print(
        f"  {name:<22} {checks_str}  {format_percent_cell(score_val, width=6)}  {format_percent_cell(strict_val, width=6)}  {bar}  T{tier}  {'review'}{focus}{stale_tag}"
        f"{placeholder_tag}{issue_tag}"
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
        _print_subjective_dimension(
            entry,
            lowest_name=lowest_name,
            bar_len=bar_len,
            review_issue_counts=review_issue_counts,
        )


__all__ = [
    "find_lowest_dimension",
    "open_review_issue_counts",
    "render_objective_dimensions",
    "render_subjective_dimensions",
    "scorecard_subjective_entries_for_status",
]
