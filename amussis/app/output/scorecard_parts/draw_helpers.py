"""Layout and drawing helpers for the editorial scorecard renderer."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from amussis.app.output.scorecard_parts.dimension_tables import (
    draw_dimension_tables,
    draw_empty_dimensions,
)
from amussis.app.output.scorecard_parts.text_layout import line_step
from amussis.app.output.scorecard_parts.theme import (
    INK,
    MUTED,
    SURFACE_BORDER,
    scale,
)
from amussis.state_score_snapshot import ScoreSnapshot


@dataclass(frozen=True)
class _InkLabel:
    """Text run drawn on a shared ink baseline."""

    text: str
    font: object
    fill: object


@dataclass(frozen=True)
class _ScaleTrack:
    """Geometry and tick typography of one 0-100 threshold track."""

    x: int
    width: int
    y: int
    label_top: int
    tick_font: object


@dataclass(frozen=True)
class _ScorecardHeaderMeta:
    """Project metadata rendered in the scorecard header's right column."""

    project_name: str
    package_version: str
    lang: str | None
    scan_date: str | None


def _summary_notes(
    scores: ScoreSnapshot,
    fonts: dict[str, object],
    summary_bottom: int,
) -> tuple[bool, str | None, int]:
    unmeasured = (
        scores.overall is None
        and scores.strict is None
        and scores.verified is None
    )
    agreement_text = (
        "All three channels agree on this scan."
        if (
            scores.overall is not None
            and scores.overall == scores.strict == scores.verified
        )
        else None
    )
    below_summary = scale(14) if unmeasured else 0
    if agreement_text:
        below_summary = scale(14) + line_step(fonts["section_note"])
    return unmeasured, agreement_text, summary_bottom + below_summary


def _draw_dimensions_section(
    draw,
    fonts: dict[str, object],
    layout: dict,
    *,
    margin: int,
    report_width: int,
) -> None:
    draw.text(
        (margin, layout["section_y"]),
        "Dimensions",
        font=fonts["section"],
        fill=INK,
    )
    for index, line in enumerate(layout["note_lines"]):
        draw.text(
            (margin, layout["note_y"] + index * line_step(fonts["section_note"])),
            line,
            font=fonts["section_note"],
            fill=INK,
        )
    if layout["tables"]:
        draw_dimension_tables(draw, layout["tables"], layout["tables_y"], fonts)
    else:
        draw_empty_dimensions(
            draw,
            layout["tables_y"],
            layout["dimensions_height"],
            fonts,
            report_width=report_width,
            margin=margin,
        )
    for index, line in enumerate(layout["footnote_lines"]):
        draw.text(
            (margin, layout["footnote_y"] + index * line_step(fonts["section_note"])),
            line,
            font=fonts["section_note"],
            fill=MUTED,
        )


def _draw_footer_section(
    draw,
    fonts: dict[str, object],
    layout: dict,
    ignore_warning: str | None,
    *,
    warning_drawer: Callable[..., object],
    margin: int,
    report_width: int,
    rule_width: int,
) -> None:
    draw.line(
        (margin, layout["footer_y"], report_width - margin, layout["footer_y"]),
        fill=SURFACE_BORDER,
        width=rule_width,
    )
    if layout["warning_lines"]:
        warning_drawer(
            draw,
            fonts,
            layout["footer_y"] + scale(12),
            ignore_warning or "",
        )

    legend_y = layout["footer_text_y"]
    draw.text((margin, legend_y), "Scale", font=fonts["footer_label"], fill=INK)
    for line in layout["scale_lines"]:
        draw.text((layout["value_x"], legend_y), line, font=fonts["footer"], fill=INK)
        legend_y += line_step(fonts["footer"])


def _footer_label_column(measure, fonts: dict[str, object]) -> int:
    return int(round(measure.textlength("Scale", font=fonts["footer_label"])))


def _table_footnote_lines(unassessed_count: int, has_tables: bool) -> list[str]:
    """Plain-language footnote: failing polarity (tables) and the unassessed count."""

    lines = (
        ["Failing counts checks still failing — lower is better."] if has_tables else []
    )
    if unassessed_count:
        noun = "dimension" if unassessed_count == 1 else "dimensions"
        verb = "awaits" if unassessed_count == 1 else "await"
        lines.append(f"{unassessed_count} subjective {noun} {verb} review.")
    return lines
