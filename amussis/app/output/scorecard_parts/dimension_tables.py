"""Dimension-table layout and rendering for the editorial scorecard."""

from __future__ import annotations

from dataclasses import dataclass

from amussis.app.output.scorecard_parts.text_layout import fit_lines, text_bbox
from amussis.app.output.scorecard_parts.theme import (
    INK,
    MUTED,
    PANEL,
    ROW_ALT,
    SURFACE_BORDER,
    fmt_score,
    scale,
    score_color,
)
from amussis.base.coercions import coerce_percent

_TABLE_HEADER_HEIGHT = scale(28)
_TABLE_BOTTOM_PAD = scale(4)
_ROW_LINE_HEIGHT = scale(13)
_ROW_VERTICAL_PAD = scale(10)


@dataclass(frozen=True)
class _DimensionRowLayout:
    score: float | None
    strict: float | None
    lines: list[str]
    height: int


@dataclass(frozen=True)
class _DimensionTableLayout:
    x: int
    width: int
    rows: list[_DimensionRowLayout]
    height: int
    name_x: int
    overall_right: int
    strict_right: int


def _score_cell(value: float | None) -> str:
    """A percentage cell for a persisted score: ``85%``, or ``n/a`` if unmeasured."""
    return "n/a" if value is None else f"{fmt_score(value)}%"


def _dimension_values(data: dict) -> tuple[float | None, float | None]:
    score = coerce_percent(data.get("score"))
    strict = coerce_percent(data.get("strict", data.get("score")))
    return score, strict


def _table_geometry(x: int, width: int) -> tuple[int, int, int, int]:
    name_x = x + scale(22)
    value_width = scale(52)
    value_gap = scale(8)
    right_pad = scale(14)
    strict_right = x + width - right_pad
    overall_right = strict_right - value_width - value_gap
    name_width = (
        overall_right - value_width - value_gap - name_x - scale(8)
    )
    return name_x, name_width, overall_right, strict_right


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
        height = max(1, len(lines)) * _ROW_LINE_HEIGHT + _ROW_VERTICAL_PAD
        score, strict = _dimension_values(data)
        laid_out.append(
            _DimensionRowLayout(
                score=score,
                strict=strict,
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
        return [], scale(78)

    single_table = len(active_dims) <= 6
    column_count = 1 if single_table else 2
    gap = scale(20)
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
        name_x, name_width, overall_right, strict_right = _table_geometry(
            x, table_width
        )
        rows, rows_height = _layout_dimension_rows(
            measure, fonts, source_rows, name_width
        )
        tables.append(
            _DimensionTableLayout(
                x=x,
                width=table_width,
                rows=rows,
                height=_TABLE_HEADER_HEIGHT + rows_height + _TABLE_BOTTOM_PAD,
                name_x=name_x,
                overall_right=overall_right,
                strict_right=strict_right,
            )
        )
    return tables, max(table.height for table in tables)


def _right_aligned_text(draw, right_x: int, y: int, text: str, font, fill) -> None:
    width = draw.textlength(text, font=font)
    draw.text((int(round(right_x - width)), y), text, font=font, fill=fill)


def _draw_dimension_table(draw, table: _DimensionTableLayout, y: int, fonts) -> None:
    bottom = y + table.height
    draw.rounded_rectangle(
        (table.x, y, table.x + table.width, bottom),
        radius=scale(8),
        fill=PANEL,
        outline=SURFACE_BORDER,
        width=1,
    )
    header_y = y + scale(8)
    draw.text(
        (table.name_x, header_y),
        "DIMENSION",
        font=fonts["table_head"],
        fill=MUTED,
    )
    for label, right in (
        ("OVERALL", table.overall_right),
        ("STRICT", table.strict_right),
    ):
        _right_aligned_text(
            draw, right, header_y, label, fonts["table_head"], MUTED
        )
    header_bottom = y + _TABLE_HEADER_HEIGHT
    draw.line(
        (table.x + scale(8), header_bottom, table.x + table.width - scale(8), header_bottom),
        fill=SURFACE_BORDER,
        width=1,
    )

    row_y = header_bottom
    for index, row in enumerate(table.rows):
        row_bottom = row_y + row.height
        if index % 2 == 1:
            draw.rectangle(
                (table.x + 1, row_y, table.x + table.width - 1, row_bottom),
                fill=ROW_ALT,
            )
        marker_width = scale(3)
        draw.rounded_rectangle(
            (
                table.x + scale(12),
                row_y + scale(8),
                table.x + scale(12) + marker_width,
                row_bottom - scale(8),
            ),
            radius=max(1, marker_width // 2),
            fill=score_color(row.score),
        )
        if row.lines:
            first_bbox = text_bbox(draw, (0, 0), row.lines[0], fonts["row"])
            first_height = first_bbox[3] - first_bbox[1]
            visual_height = (len(row.lines) - 1) * _ROW_LINE_HEIGHT + first_height
            text_y = row_y + (row.height - visual_height) // 2 - first_bbox[1]
            for line in row.lines:
                draw.text((table.name_x, text_y), line, font=fonts["row"], fill=INK)
                text_y += _ROW_LINE_HEIGHT

        for value, right in (
            (row.score, table.overall_right),
            (row.strict, table.strict_right),
        ):
            text = _score_cell(value)
            bbox = text_bbox(draw, (0, 0), text, fonts["number"])
            text_height = bbox[3] - bbox[1]
            number_y = row_y + (row.height - text_height) // 2 - bbox[1]
            _right_aligned_text(
                draw,
                right,
                number_y,
                text,
                fonts["number"],
                INK if value is not None else MUTED,
            )
        if index < len(table.rows) - 1:
            draw.line(
                (
                    table.x + scale(10),
                    row_bottom,
                    table.x + table.width - scale(10),
                    row_bottom,
                ),
                fill=SURFACE_BORDER,
                width=1,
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
    draw.rounded_rectangle(
        (margin, y, report_width - margin, y + height),
        radius=scale(8),
        fill=PANEL,
        outline=SURFACE_BORDER,
        width=1,
    )
    draw.text(
        (margin + scale(22), y + scale(18)),
        "No measured dimensions yet",
        font=fonts["row_bold"],
        fill=INK,
    )
    draw.text(
        (margin + scale(22), y + scale(40)),
        "Run a scan to measure dimensional health.",
        font=fonts["row"],
        fill=MUTED,
    )


__all__ = [
    "draw_dimension_tables",
    "draw_empty_dimensions",
    "layout_dimension_tables",
]
