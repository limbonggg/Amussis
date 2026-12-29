"""Dimension-table layout and rendering for the editorial scorecard.

One edge language: hairline rules and square corners. There is no panel fill
and no zebra striping; rows separate through alignment, hairline dividers,
and generous row padding. Rows carry no markers: semantic colour lives
in the report's bar fills alone.
"""

from __future__ import annotations

from dataclasses import dataclass

from amussis.app.output.scorecard_parts.text_layout import fit_lines, line_step, text_bbox
from amussis.app.output.scorecard_parts.theme import (
    INK,
    MUTED,
    SURFACE_BORDER,
    scale,
)
from amussis.base.coercions import coerce_count, coerce_percent

_TABLE_HEADER_HEIGHT = scale(26)
_TABLE_HEADER_RULE_GAP = scale(6)
_TABLE_BOTTOM_PAD = scale(4)
_ROW_LEADING_PAD = scale(4)
_ROW_VERTICAL_PAD = scale(14)



_NAME_INDENT = scale(16)
_VALUE_WIDTH = scale(52)
_VALUE_GAP = scale(12)
_NAME_TAIL_GAP = scale(8)
_RULE_WIDTH = scale(1)


@dataclass(frozen=True)
class _RightAlignedText:
    right_x: int
    y: int
    text: str
    font: object
    fill: object


@dataclass(frozen=True)
class _DimensionRowLayout:
    score: float | None
    strict: float | None
    verified: float | None
    checks_text: str
    lines: list[str]
    height: int


@dataclass(frozen=True)
class _DimensionTableLayout:
    x: int
    width: int
    rows: list[_DimensionRowLayout]
    height: int
    name_x: int
    checks_right: int
    overall_right: int
    strict_right: int
    verified_right: int


def _score_cell(value: float | None) -> str:
    """A fixed one-decimal percentage cell: ``85.0%``, or ``n/a`` if unmeasured."""
    return "n/a" if value is None else f"{value:.1f}%"


def _dimension_values(data: dict) -> tuple[float | None, float | None, float | None]:
    score = coerce_percent(data.get("score"))
    strict = coerce_percent(data.get("strict", data.get("score")))
    verified = coerce_percent(data.get("verified_strict_score"))
    return score, strict, verified


def _checks_cell(data: dict) -> str:
    """A failing/total checks cell: ``8/16``, or ``n/a`` without counts."""
    failing = coerce_count(data.get("failing"))
    checks = coerce_count(data.get("checks"))
    if failing is None or checks is None:
        return "n/a"
    return f"{failing}/{checks}"


def _table_geometry(x: int, width: int) -> tuple[int, int, int, int, int, int]:
    verified_right = x + width
    strict_right = verified_right - _VALUE_WIDTH - _VALUE_GAP
    overall_right = strict_right - _VALUE_WIDTH - _VALUE_GAP
    checks_right = overall_right - _VALUE_WIDTH - _VALUE_GAP
    name_x = x + _NAME_INDENT
    name_width = checks_right - _VALUE_GAP - name_x - _NAME_TAIL_GAP
    return name_x, name_width, checks_right, overall_right, strict_right, verified_right


def _layout_dimension_rows(
    measure,
    fonts: dict[str, object],
    rows: list[tuple[str, dict]],
    name_width: int,
) -> tuple[list[_DimensionRowLayout], int]:
    laid_out: list[_DimensionRowLayout] = []
    total_height = 0
    for name, data in rows:
        lines = fit_lines(measure, name, fonts["row"], name_width, max_lines=2)
        height = max(1, len(lines)) * line_step(fonts["row"], _ROW_LEADING_PAD) + _ROW_VERTICAL_PAD
        score, strict, verified = _dimension_values(data)
        laid_out.append(
            _DimensionRowLayout(
                score=score,
                strict=strict,
                verified=verified,
                checks_text=_checks_cell(data),
                lines=lines,
                height=height,
            )
        )
        total_height += height
    return laid_out, total_height


def layout_dimension_tables(
    measure,
    fonts: dict[str, object],
    active_dims: list[tuple[str, dict]],
    *,
    content_width: int,
    margin: int,
) -> tuple[list[_DimensionTableLayout], int]:
    """Layout measured dimension rows in one full table or two balanced tables."""
    if not active_dims:
        return [], scale(64)

    single_table = len(active_dims) <= 6
    column_count = 1 if single_table else 2
    gap = scale(24)
    if column_count == 1:
        table_width = content_width
    else:
        table_width = (content_width - gap) // 2

    rows_per_column = (len(active_dims) + column_count - 1) // column_count
    tables: list[_DimensionTableLayout] = []
    for column in range(column_count):
        start = column * rows_per_column
        source_rows = active_dims[start : start + rows_per_column]
        if not source_rows:
            continue
        x = margin + column * (table_width + gap)
        (
            name_x,
            name_width,
            checks_right,
            overall_right,
            strict_right,
            verified_right,
        ) = _table_geometry(x, table_width)
        rows, rows_height = _layout_dimension_rows(
            measure, fonts, source_rows, name_width
        )
        tables.append(
            _DimensionTableLayout(
                x=x,
                width=table_width,
                rows=rows,
                height=(
                    _TABLE_HEADER_HEIGHT
                    + _TABLE_HEADER_RULE_GAP
                    + rows_height
                    + _TABLE_BOTTOM_PAD
                ),
                name_x=name_x,
                checks_right=checks_right,
                overall_right=overall_right,
                strict_right=strict_right,
                verified_right=verified_right,
            )
        )
    return tables, max(table.height for table in tables)


def _right_aligned_text(draw, label: _RightAlignedText) -> None:
    width = draw.textlength(label.text, font=label.font)
    draw.text(
        (int(round(label.right_x - width)), label.y),
        label.text,
        font=label.font,
        fill=label.fill,
    )


def _draw_table_header(draw, table: _DimensionTableLayout, y: int, fonts) -> int:
    header_y = y + scale(4)
    draw.text(
        (table.name_x, header_y),
        "Dimension",
        font=fonts["table_head"],
        fill=MUTED,
    )
    for label, right in (
        ("Failing", table.checks_right),
        ("Overall", table.overall_right),
        ("Strict", table.strict_right),
        ("Verified", table.verified_right),
    ):
        _right_aligned_text(
            draw,
            _RightAlignedText(
                right, header_y, label, fonts["table_head"], MUTED
            ),
        )

    header_rule_y = y + _TABLE_HEADER_HEIGHT
    draw.line(
        (table.x, header_rule_y, table.x + table.width, header_rule_y),
        fill=SURFACE_BORDER,
        width=_RULE_WIDTH,
    )
    return header_rule_y + _TABLE_HEADER_RULE_GAP


def _draw_row_name_lines(
    draw,
    table: _DimensionTableLayout,
    row: _DimensionRowLayout,
    row_y: int,
    fonts,
) -> None:
    if not row.lines:
        return
    first_bbox = text_bbox(draw, (0, 0), row.lines[0], fonts["row"])
    first_height = first_bbox[3] - first_bbox[1]
    row_line_height = line_step(fonts["row"], _ROW_LEADING_PAD)
    visual_height = (len(row.lines) - 1) * row_line_height + first_height
    text_y = row_y + (row.height - visual_height) // 2 - first_bbox[1]
    for line in row.lines:
        draw.text((table.name_x, text_y), line, font=fonts["row"], fill=INK)
        text_y += row_line_height


def _draw_row_cells(
    draw,
    table: _DimensionTableLayout,
    row: _DimensionRowLayout,
    row_y: int,
    fonts,
) -> None:
    for text, right, is_na in (
        (row.checks_text, table.checks_right, row.checks_text == "n/a"),
        (_score_cell(row.score), table.overall_right, row.score is None),
        (_score_cell(row.strict), table.strict_right, row.strict is None),
        (
            _score_cell(row.verified),
            table.verified_right,
            row.verified is None,
        ),
    ):
        bbox = text_bbox(draw, (0, 0), text, fonts["number"])
        text_height = bbox[3] - bbox[1]
        number_y = row_y + (row.height - text_height) // 2 - bbox[1]
        _right_aligned_text(
            draw,
            _RightAlignedText(
                right,
                number_y,
                text,
                fonts["number"],
                MUTED if is_na else INK,
            ),
        )


def _draw_dimension_table(draw, table: _DimensionTableLayout, y: int, fonts) -> None:
    row_y = _draw_table_header(draw, table, y, fonts)
    for index, row in enumerate(table.rows):
        row_bottom = row_y + row.height
        _draw_row_name_lines(draw, table, row, row_y, fonts)
        _draw_row_cells(draw, table, row, row_y, fonts)
        if index < len(table.rows) - 1:
            draw.line(
                (
                    table.x,
                    row_bottom,
                    table.x + table.width,
                    row_bottom,
                ),
                fill=SURFACE_BORDER,
                width=_RULE_WIDTH,
            )
        row_y = row_bottom


def draw_dimension_tables(draw, tables: list[_DimensionTableLayout], y: int, fonts) -> None:
    """Draw all laid-out dimension tables at the same vertical origin."""
    for table in tables:
        _draw_dimension_table(draw, table, y, fonts)


def draw_empty_dimensions(
    draw,
    y: int,
    height: int,
    fonts,
    *,
    report_width: int,
    margin: int,
) -> None:
    """Draw the truthful empty state when no dimension has scan evidence."""
    del height
    draw.line(
        (margin, y, report_width - margin, y),
        fill=SURFACE_BORDER,
        width=_RULE_WIDTH,
    )
    draw.text(
        (margin, y + scale(10)),
        "No measured dimensions yet",
        font=fonts["row_bold"],
        fill=INK,
    )
    draw.text(
        (margin, y + scale(38)),
        "Run a scan to measure dimensional health.",
        font=fonts["row"],
        fill=MUTED,
    )


__all__ = [
    "draw_dimension_tables",
    "draw_empty_dimensions",
    "layout_dimension_tables",
]
