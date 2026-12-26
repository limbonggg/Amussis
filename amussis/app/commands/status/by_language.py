"""Per-language status terminal rendering and score formatting helpers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import cast

from amussis.app.commands.helpers.by_language import reduced_coverage_message
from amussis.app.commands.helpers.rendering import format_strict_target_progress
from amussis.base.coercions import coerce_count, coerce_mapping, coerce_percent
from amussis.base.config import ConfigView
from amussis.base.output.terminal import colorize, safe_display
from amussis.base.rounding import display_score
from amussis.intelligence.narrative.signals import (
    compute_strict_target,
    count_blocking_open,
    scoped_issues,
)
from amussis.intelligence.narrative.types import StrictTarget
from amussis.state_io import StateModel


def format_score(value: object) -> str:
    """One decimal for a measured score, ``n/a`` for a language never scored.

    A language state can exist with no score at all (its scan was interrupted
    before scoring, or it has never been scored since the last reset). Printing
    ``0.0`` there claims the language scored zero; printing ``n/a`` says what is
    true, and matches the ``n/a`` the single-language dashboard shows.

    ``display_score`` is idempotent on the already-rounded aggregate path and
    keeps a legacy per-language ``99.96`` from printing ``100.0`` — the single
    number an agent scanning this row would never question.
    """
    number = coerce_percent(value)
    return "n/a" if number is None else f"{display_score(number):.1f}"


def format_count(value: object) -> str:
    """A persisted count as text, or ``n/a`` when it is unreadable.

    ``row["open"]`` and ``row["scan_count"]`` arrive through ``coerce_count``;
    printing the raw value rendered ``None``/``abc`` mid-sentence.
    """
    count = coerce_count(value)
    return "n/a" if count is None else str(count)


def _partial_scope_suffix(record: Mapping[str, object], separator: str) -> str:
    """Qualify a line when the record covers only part of the project."""
    if not record.get("partial_scope"):
        return ""
    qualification = record.get("scope_qualification")
    if qualification:
        return (
            f"{separator}partial scope "
            f"({safe_display(str(qualification), limit=0)})"
        )
    return f"{separator}partial scope"


def _aggregate_line(aggregate: Mapping[str, object]) -> str:
    line = (
        f"  Overall {format_score(aggregate['overall_score'])} | "
        f"Strict {format_score(aggregate['strict_score'])} | "
        f"Open {format_count(aggregate['open'])}"
    )
    return line + _partial_scope_suffix(aggregate, " | ")


def _row_line(row: Mapping[str, object]) -> str:
    line = (
        f"  {row['language']}: overall {format_score(row['overall_score'])}, "
        f"strict {format_score(row['strict_score'])}, "
        f"open {format_count(row['open'])}, "
        f"scans {format_count(row['scan_count'])}"
    )
    return line + _partial_scope_suffix(row, ", ")


def _reduced_coverage_caveat(rows: list[dict[str, object]]) -> str | None:
    coverage: dict[str, object] = {}
    for row in rows:
        coverage.update(coerce_mapping(row.get("scan_coverage")))
    return reduced_coverage_message(coverage)


def by_language_strict_target(
    state: StateModel,
    aggregate: dict[str, object] | None,
    settings: ConfigView,
) -> StrictTarget:
    """The strict-target context for the whole-document aggregate."""
    strict_score = cast(float | None, (aggregate or {}).get("strict_score"))
    return compute_strict_target(
        strict_score,
        settings,
        blocking_open=count_blocking_open(scoped_issues(state)),
    )


def _print_blocking_open_lines(strict_target: StrictTarget) -> None:
    if not strict_target.get("blocking_open"):
        return
    lines, _target, _gap = format_strict_target_progress(strict_target)
    for message, style in lines:
        print(colorize(message, style))


def render_by_language_status(
    rows: list[dict[str, object]],
    aggregate: dict[str, object] | None,
    *,
    state: StateModel,
    settings: ConfigView,
) -> None:
    """Print the terminal per-language dashboard for one project state."""
    print(colorize("\nAmussis Status by Language\n", "bold"))
    print(
        colorize(
            "  Aggregate: whole-document score over the one project state", "dim"
        )
    )
    if aggregate:
        print(_aggregate_line(aggregate))
    strict_target = by_language_strict_target(state, aggregate, settings)
    _print_blocking_open_lines(strict_target)
    reduced_message = _reduced_coverage_caveat(rows)
    if reduced_message:
        print(colorize(f"  * {safe_display(reduced_message, limit=0)}", "yellow"))
    print()
    for row in rows:
        print(_row_line(row))
