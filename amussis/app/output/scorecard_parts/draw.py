"""Internal editorial report renderer for the Amussis scorecard."""

from __future__ import annotations

import importlib

from amussis.app.output.scorecard_parts.dimension_tables import (
    draw_dimension_tables,
    draw_empty_dimensions,
    layout_dimension_tables,
)
from amussis.app.output.scorecard_parts.mark import draw_scan_lens
from amussis.app.output.scorecard_parts.text_layout import fit_lines
from amussis.app.output.scorecard_parts.theme import (
    DEEP_TEAL,
    INK,
    MUTED,
    PAPER,
    RUST,
    SURFACE_BORDER,
    fmt_score,
    load_font,
    scale,
    score_color,
)
from amussis.state_score_snapshot import ScoreSnapshot

_REPORT_WIDTH = scale(780)
_MARGIN = scale(28)
_CONTENT_WIDTH = _REPORT_WIDTH - 2 * _MARGIN


def _fonts() -> dict[str, object]:
    return {
        "brand": load_font(22, bold=True),
        "kicker": load_font(8, bold=True),
        "meta_label": load_font(8, bold=True),
        "project": load_font(12, bold=True),
        "meta": load_font(9),
        "summary_label": load_font(8, bold=True),
        "summary_note": load_font(9),
        "overall": load_font(52, bold=True),
        "secondary_score": load_font(26, bold=True),
        "section": load_font(11, bold=True),
        "section_note": load_font(9),
        "table_head": load_font(8, bold=True),
        "row": load_font(10),
        "row_bold": load_font(10, bold=True),
        "number": load_font(10, bold=True),
        "footer": load_font(9),
    }



def _summary_value(value: float | None) -> str:
    if value is None:
        return "N/A"
    return f"{fmt_score(value)}%"


def _layout_header(measure, fonts: dict[str, object], project_name: str) -> dict:
    lens_size = scale(54)
    text_x = _MARGIN + lens_size + scale(18)
    meta_width = scale(124)
    project_width = _REPORT_WIDTH - _MARGIN - meta_width - scale(14) - text_x
    project_lines = fit_lines(
        measure, project_name, fonts["project"], project_width, max_lines=2
    )

    lens_bottom = scale(28) + lens_size
    project_label_y = scale(28) + scale(34)
    project_y = project_label_y + scale(12)
    project_bottom = project_y + len(project_lines) * scale(15)
    height = max(lens_bottom, project_bottom) + scale(18)
    return {
        "height": height,
        "lens_box": (_MARGIN, scale(28), _MARGIN + lens_size, scale(28) + lens_size),
        "text_x": text_x,
        "meta_width": meta_width,
        "project_label_y": project_label_y,
        "project_y": project_y,
        "project_lines": project_lines,
    }


def _summary_channels(
    measure,
    fonts: dict[str, object],
    scores: ScoreSnapshot,
) -> list[dict]:
    unmeasured = scores.overall is None and scores.strict is None and scores.verified is None
    overall_note = (
        "No scan measurement yet"
        if unmeasured
        else "Lenient score — the default health measure."
    )
    specs = [
        (
            "OVERALL",
            scores.overall,
            overall_note,
            fonts["overall"],
            scale(240),
            _MARGIN,
        ),
        (
            "STRICT",
            scores.strict,
            "Counts wontfix as open debt.",
            fonts["secondary_score"],
            scale(170),
            scale(326),
        ),
        (
            "VERIFIED STRICT",
            scores.verified,
            "Credits only scan-confirmed resolutions.",
            fonts["secondary_score"],
            scale(190),
            scale(536),
        ),
    ]
    channels = []
    for label, value, note, value_font, width, x in specs:
        note_lines = fit_lines(
            measure, note, fonts["summary_note"], width, max_lines=2
        )
        channels.append(
            {
                "label": label,
                "value": value,
                "text": _summary_value(value),
                "font": value_font,
                "x": x,
                "note_lines": note_lines,
            }
        )
    return channels


def _summary_bottom(channels: list[dict], sy: int) -> tuple[int, int, int]:
    baseline = sy + scale(78)
    max_descent = 0
    for channel in channels:
        ascent, descent = channel["font"].getmetrics()
        del ascent
        max_descent = max(max_descent, descent)
    note_y = baseline + max_descent + scale(8)
    max_note_lines = max(len(channel["note_lines"]) for channel in channels)
    bottom = note_y + max_note_lines * scale(13) + scale(10)
    return baseline, note_y, bottom



def _footer_lines(measure, fonts: dict[str, object], ignore_warning: str | None):
    specs = []
    if ignore_warning:
        specs.append((ignore_warning, fonts["footer"], RUST))
    specs.extend(
        [
            (
                "Overall is lenient. Strict counts wontfix and unverified "
                "auto-resolutions; verified strict credits scan-confirmed "
                "resolutions only.",
                fonts["footer"],
                MUTED,
            ),
            (
                "N/A means not measured. Row markers: teal ≥90, amber 70–89, "
                "rust <70, grey unmeasured.",
                fonts["footer"],
                MUTED,
            ),
        ]
    )
    lines = []
    for text, font, fill in specs:
        for line in fit_lines(
            measure, text, font, _CONTENT_WIDTH, max_lines=3
        ):
            lines.append((line, font, fill))
    return lines


def _draw_header(
    draw,
    layout: dict,
    fonts: dict[str, object],
    package_version: str,
    lang: str | None,
) -> None:
    draw_scan_lens(draw, layout["lens_box"])
    text_x = layout["text_x"]
    brand_y = scale(28)
    draw.text((text_x, brand_y), "Amussis", font=fonts["brand"], fill=INK)
    brand_width = draw.textlength("Amussis", font=fonts["brand"])
    draw.text(
        (text_x + brand_width + scale(14), brand_y + scale(12)),
        "CODE HEALTH REPORT",
        font=fonts["kicker"],
        fill=DEEP_TEAL,
    )
    draw.text(
        (text_x, layout["project_label_y"]),
        "PROJECT",
        font=fonts["meta_label"],
        fill=MUTED,
    )
    y = layout["project_y"]
    for line in layout["project_lines"]:
        draw.text((text_x, y), line, font=fonts["project"], fill=INK)
        y += scale(15)

    meta_x = _REPORT_WIDTH - _MARGIN - layout["meta_width"]
    meta_y = scale(31)
    draw.text(
        (meta_x, meta_y),
        "SCAN CONTEXT",
        font=fonts["meta_label"],
        fill=MUTED,
    )
    meta_y += scale(14)
    language = f"Language: {lang}" if lang else "Language: unknown"
    version = f"Amussis: {package_version}"
    for text in (language, version):
        lines = fit_lines(
            draw, text, fonts["meta"], layout["meta_width"], max_lines=1
        )
        if lines:
            draw.text((meta_x, meta_y), lines[0], font=fonts["meta"], fill=INK)
        meta_y += scale(14)

    rule_y = layout["height"] - scale(12)
    draw.line(
        (_MARGIN, rule_y, _REPORT_WIDTH - _MARGIN, rule_y),
        fill=DEEP_TEAL,
        width=scale(1),
    )


def _draw_summary(
    draw,
    channels: list[dict],
    fonts: dict[str, object],
    sy: int,
    baseline: int,
    note_y: int,
    bottom: int,
) -> None:
    for x in (scale(308), scale(518)):
        draw.line((x, sy + scale(6), x, bottom - scale(8)), fill=SURFACE_BORDER, width=1)

    for channel in channels:
        x = channel["x"]
        draw.text(
            (x, sy + scale(4)),
            channel["label"],
            font=fonts["summary_label"],
            fill=MUTED,
        )
        value = channel["value"]
        fill = MUTED if value is None else score_color(value)
        ascent, _descent = channel["font"].getmetrics()
        draw.text(
            (x, baseline - ascent),
            channel["text"],
            font=channel["font"],
            fill=fill,
        )
        y = note_y
        for line in channel["note_lines"]:
            draw.text((x, y), line, font=fonts["summary_note"], fill=MUTED)
            y += scale(13)



def render_scorecard(
    scores: ScoreSnapshot,
    active_dims: list[tuple[str, dict]],
    project_name: str,
    package_version: str,
    lang: str | None,
    ignore_warning: str | None,
) -> object:
    """Render the branded editorial report and return a Pillow RGB image."""
    image_mod = importlib.import_module("PIL.Image")
    image_draw_mod = importlib.import_module("PIL.ImageDraw")

    measure_image = image_mod.new("RGB", (8, 8), PAPER)
    measure = image_draw_mod.Draw(measure_image)
    fonts = _fonts()

    header = _layout_header(measure, fonts, project_name)
    sy = header["height"] + scale(10)
    channels = _summary_channels(measure, fonts, scores)
    baseline, note_y, summary_bottom = _summary_bottom(channels, sy)

    section_y = summary_bottom + scale(12)
    tables_y = section_y + scale(32)
    tables, dimensions_height = layout_dimension_tables(
        measure,
        fonts,
        active_dims,
        content_width=_CONTENT_WIDTH,
        margin=_MARGIN,
    )

    footer_y = tables_y + dimensions_height + scale(16)
    footer = _footer_lines(measure, fonts, ignore_warning)
    footer_height = scale(9) + len(footer) * scale(13) + scale(10)
    height = footer_y + footer_height

    image = image_mod.new("RGB", (_REPORT_WIDTH, height), PAPER)
    draw = image_draw_mod.Draw(image)

    _draw_header(draw, header, fonts, package_version, lang)
    _draw_summary(draw, channels, fonts, sy, baseline, note_y, summary_bottom)

    section_title = "DIMENSION HEALTH"
    draw.text(
        (_MARGIN, section_y),
        section_title,
        font=fonts["section"],
        fill=INK,
    )
    title_width = draw.textlength(section_title, font=fonts["section"])
    draw.text(
        (_MARGIN + title_width + scale(14), section_y + scale(3)),
        "Measured rows; overall is lenient.",
        font=fonts["section_note"],
        fill=MUTED,
    )

    if tables:
        draw_dimension_tables(draw, tables, tables_y, fonts)
    else:
        draw_empty_dimensions(
            draw,
            tables_y,
            dimensions_height,
            fonts,
            report_width=_REPORT_WIDTH,
            margin=_MARGIN,
        )

    draw.line(
        (_MARGIN, footer_y, _REPORT_WIDTH - _MARGIN, footer_y),
        fill=SURFACE_BORDER,
        width=1,
    )
    footer_text_y = footer_y + scale(9)
    for line, font, fill in footer:
        draw.text((_MARGIN, footer_text_y), line, font=font, fill=fill)
        footer_text_y += scale(13)

    return image


__all__ = ["render_scorecard"]
