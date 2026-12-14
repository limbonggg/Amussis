"""Editorial report renderer for the Amussis scorecard.

Design contract for the redesigned report:

* One edge language: every rule and every scale tick is one hairline ink
  (:data:`SURFACE_BORDER`), and every container, bar and marker is
  square-cornered — no panels, no zebra striping, no rounded pills.
* Three typographic levels: hero score numerals (INK), body, and small
  labels. Everything is sentence case -- there is no all-caps level.
* The summary band is an equal-weight triptych (Strict / Overall / Verified
  strict), identical numeral size, with one visualization per channel: a
  square 0-100 threshold track carrying the score's own 70 and 90 cutoffs,
  plus a one-line plain-language definition of what that channel counts.
* Honesty is non-negotiable: unmeasured channels render N/A on an empty
  track, unmeasured table cells render ``n/a``, and the verified-strict lens
  is explained in the section note rather than silently dropped.
"""

from __future__ import annotations

import importlib

from amussis.app.output.scorecard_parts.dimension_tables import (
    draw_dimension_tables,
    draw_empty_dimensions,
    layout_dimension_tables,
)
from amussis.app.output.scorecard_parts.mark import draw_scan_lens
from amussis.app.output.scorecard_parts.text_layout import fit_lines, line_step, text_height
from amussis.app.output.scorecard_parts.theme import (
    BAR_TRACK,
    INK,
    MUTED,
    PAPER,
    SURFACE_BORDER,
    load_font,
    scale,
    score_color,
)
from amussis.base.rounding import display_score_int
from amussis.state_score_snapshot import ScoreSnapshot

_REPORT_WIDTH = scale(780)
_MARGIN = scale(28)
_CONTENT_WIDTH = _REPORT_WIDTH - 2 * _MARGIN
_RULE_WIDTH = scale(1)
_BAR_HEIGHT = scale(12)
_TICKS = (70, 90)

_CHANNEL_SPECS = (
    ("Strict", "issues marked won't fix still count as debt"),
    ("Overall", "every open issue counts; the lenient default"),
    ("Verified strict", "only scan-confirmed fixes are credited"),
)

_SECTION_NOTE = (
    "Strict repeats overall when nothing is marked won't fix or left "
    "unverified — verified strict is whole-report."
)

_UNMEASURED_NOTE = "No scan measurement yet — run a scan to measure these scores."

_FOOTER_SCALE = (
    "bars run 0–100; 70 is the passing line, 90 is excellent; " "n/a marks unmeasured scores."
)
_NOTE_MEASURE = scale(345)


def _fonts() -> dict[str, object]:
    return {
        "brand": load_font(22, bold=True),
        "report_title": load_font(17),
        "project": load_font(16),
        "meta": load_font(13),
        "channel_label": load_font(14, bold=True),
        "hero": load_font(44, bold=True),
        "bar_tick": load_font(12, bold=True),
        "definition": load_font(13),
        "section": load_font(17, bold=True),
        "section_note": load_font(13),
        "table_head": load_font(13, bold=True),
        "row": load_font(15),
        "row_bold": load_font(15, bold=True),
        "number": load_font(15, bold=True),
        "footer": load_font(13),
        "footer_label": load_font(13, bold=True),
        "warning": load_font(13, bold=True),
    }


def _ascent(font) -> int:
    return font.getmetrics()[0]


def _descent(font) -> int:
    return font.getmetrics()[1]


def _draw_baseline(draw, x, baseline, text, font, fill) -> None:
    draw.text((x, baseline - _ascent(font)), text, font=font, fill=fill)


def _draw_baseline_right(draw, right, baseline, text, font, fill) -> None:
    width = draw.textlength(text, font=font)
    _draw_baseline(draw, int(round(right - width)), baseline, text, font, fill)


def _layout_header(
    measure,
    fonts: dict[str, object],
    project_name: str,
    meta_text: str,
) -> dict:
    """One header lockup: mark, wordmark, report title, project, scan context.

    A two-column grid on shared baselines: the mark spans both, the wordmark
    and report title stack on the left, and the project name with the
    scan-context line stack right-aligned on the right. Nothing floats.
    """
    top = scale(24)
    lens_size = scale(40)
    text_x = _MARGIN + lens_size + scale(18)
    baseline_a = top + _ascent(fonts["brand"])
    baseline_b = baseline_a + scale(22)
    brand_width = int(round(measure.textlength("Amussis", font=fonts["brand"])))
    title_width = int(
        round(measure.textlength("Code health report", font=fonts["report_title"]))
    )
    lockup_width = max(brand_width, title_width)
    project_width = (_REPORT_WIDTH - _MARGIN) - (text_x + lockup_width) - scale(24)
    project_lines = fit_lines(
        measure, project_name, fonts["project"], project_width, max_lines=2
    ) or [""]

    project_line_height = line_step(fonts["project"])
    last_project_baseline = baseline_a + (len(project_lines) - 1) * project_line_height
    meta_baseline = last_project_baseline + scale(22)
    title_bottom = baseline_b + _descent(fonts["report_title"])
    meta_bottom = meta_baseline + _descent(fonts["meta"])
    block_bottom = max(title_bottom, meta_bottom)
    lens_y = (top + block_bottom) // 2 - lens_size // 2
    height = max(lens_y + lens_size, block_bottom) + scale(16)
    return {
        "height": height,
        "lens_box": (_MARGIN, lens_y, _MARGIN + lens_size, lens_y + lens_size),
        "baseline_a": baseline_a,
        "baseline_b": baseline_b,
        "text_x": text_x,
        "meta_text": meta_text,
        "meta_baseline": meta_baseline,
        "project_lines": project_lines,
        "project_line_height": project_line_height,
    }


def _draw_header(draw, layout: dict, fonts: dict[str, object]) -> None:
    draw_scan_lens(draw, layout["lens_box"])
    _draw_baseline(
        draw, layout["text_x"], layout["baseline_a"], "Amussis", fonts["brand"], INK
    )
    _draw_baseline(
        draw,
        layout["text_x"],
        layout["baseline_b"],
        "Code health report",
        fonts["report_title"],
        INK,
    )
    right = _REPORT_WIDTH - _MARGIN
    for index, line in enumerate(layout["project_lines"]):
        _draw_baseline_right(
            draw,
            right,
            layout["baseline_a"] + index * layout["project_line_height"],
            line,
            fonts["project"],
            INK,
        )
    _draw_baseline_right(
        draw,
        right,
        layout["meta_baseline"],
        layout["meta_text"],
        fonts["meta"],
        INK,
    )
    draw.line(
        (_MARGIN, layout["height"], _REPORT_WIDTH - _MARGIN, layout["height"]),
        fill=SURFACE_BORDER,
        width=_RULE_WIDTH,
    )


def _channel_columns() -> list[tuple[int, int]]:
    """Three equal-weight columns with equal gutters across the content width."""
    gap = scale(24)
    width = (_CONTENT_WIDTH - 2 * gap) // 3
    last_width = _CONTENT_WIDTH - 2 * (width + gap)
    columns = []
    for index in range(3):
        x = _MARGIN + index * (width + gap)
        columns.append((x, width if index < 2 else last_width))
    return columns


def _layout_summary(
    measure,
    fonts: dict[str, object],
    scores: ScoreSnapshot,
    top: int,
) -> tuple[list[dict], dict]:
    """Lay out the equal-weight triptych: label, numeral, scale, definition."""
    hero_ascent, hero_descent = fonts["hero"].getmetrics()
    label_bottom = top + text_height(fonts["channel_label"])
    hero_baseline = label_bottom + scale(4) + hero_ascent
    hero_bottom = hero_baseline + hero_descent
    tick_label_top = hero_bottom + scale(4)
    tick_label_bottom = tick_label_top + text_height(fonts["bar_tick"])
    bar_y = tick_label_bottom + scale(6)  # label gap above the track
    definition_y = bar_y + _BAR_HEIGHT + scale(12)

    columns = _channel_columns()
    values = (scores.strict, scores.overall, scores.verified)
    channels = []
    max_definition_lines = 1
    for (_label, note), value, (x, width) in zip(
        _CHANNEL_SPECS, values, columns
    ):
        definition_lines = fit_lines(
            measure, note, fonts["definition"], width, max_lines=2
        )
        max_definition_lines = max(max_definition_lines, len(definition_lines))
        channels.append(
            {
                "label": _label,
                "value": value,
                "text": "N/A" if value is None else f"{display_score_int(value)}%",
                "x": x,
                "width": width,
                "definition_lines": definition_lines,
            }
        )
    bottom = definition_y + max_definition_lines * line_step(fonts["definition"])
    geometry = {
        "hero_baseline": hero_baseline,
        "tick_label_top": tick_label_top,
        "bar_y": bar_y,
        "definition_y": definition_y,
        "bottom": bottom,
    }
    return channels, geometry


def _draw_threshold_bar(draw, x, width, y, value, tick_font) -> None:
    """A square 0-100 track with the score's own 70 and 90 cutoffs marked.

    Each threshold is a thin ink rule spanning the track, with its bold
    label above the bar; the 0 and 100 ends of the scale are labelled
    where the bar's square edges sit. Unmeasured values keep the full
    empty track without inventing a score.
    """
    draw.rectangle((x, y, x + width - 1, y + _BAR_HEIGHT - 1), fill=BAR_TRACK)
    if value is not None:
        fill_width = int(round((width - 1) * value / 100.0))
        if fill_width > 0:
            draw.rectangle(
                (x, y, x + fill_width - 1, y + _BAR_HEIGHT - 1),
                fill=score_color(value),
            )
    label_top = y - scale(6) - text_height(tick_font)
    for pct in (0, 100):
        _draw_scale_end(draw, x, width, pct, tick_font, label_top)
    for pct in _TICKS:
        _draw_scale_tick(draw, x, width, y, pct, tick_font, label_top)


def _draw_scale_tick(draw, x, width, y, pct, font, label_top) -> None:
    """One threshold marker: a thin ink rule spanning the track, plus its label."""
    tick_x = x + int(round((width - 1) * pct / 100.0))
    draw.line(
        (tick_x, y, tick_x, y + _BAR_HEIGHT - 1),
        fill=INK,
        width=_RULE_WIDTH,
    )
    label = str(pct)
    label_width = draw.textlength(label, font=font)
    draw.text(
        (int(round(tick_x - label_width / 2)), label_top),
        label,
        font=font,
        fill=INK,
    )


def _draw_scale_end(draw, x, width, pct, font, label_top) -> None:
    """One 0/100 anchor label: 0 flush with the left edge, 100 centred on it."""
    label = str(pct)
    label_width = draw.textlength(label, font=font)
    edge_x = x if pct == 0 else x + width - 1
    left = x if pct == 0 else int(round(edge_x - label_width / 2))
    draw.text((left, label_top), label, font=font, fill=INK)


def _draw_summary(
    draw,
    channels: list[dict],
    geometry: dict,
    fonts: dict[str, object],
    top: int,
) -> None:
    for channel in channels:
        x = channel["x"]
        draw.text((x, top), channel["label"], font=fonts["channel_label"], fill=INK)
        fill = MUTED if channel["value"] is None else INK
        _draw_baseline(
            draw, x, geometry["hero_baseline"], channel["text"], fonts["hero"], fill
        )
        _draw_threshold_bar(
            draw,
            x,
            channel["width"],
            geometry["bar_y"],
            channel["value"],
            fonts["bar_tick"],
        )
        definition_y = geometry["definition_y"]
        for line in channel["definition_lines"]:
            draw.text((x, definition_y), line, font=fonts["definition"], fill=MUTED)
            definition_y += line_step(fonts["definition"])


def _draw_warning_line(draw, fonts: dict[str, object], y: int, warning: str) -> int:
    """Draw the ignore-suppression warning: an ink marker beside ink text."""
    draw.rectangle(
        (_MARGIN, y + scale(3), _MARGIN + _RULE_WIDTH, y + scale(12)),
        fill=INK,
    )
    lines = fit_lines(
        draw,
        warning,
        fonts["warning"],
        _CONTENT_WIDTH - scale(14),
        max_lines=2,
    )
    text_x = _MARGIN + scale(14)
    for line in lines:
        draw.text((text_x, y), line, font=fonts["warning"], fill=INK)
        y += line_step(fonts["warning"])
    return y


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


def format_scorecard(
    scores: ScoreSnapshot,
    active_dims: list[tuple[str, dict]],
    project_name: str,
    package_version: str,
    lang: str | None,
    ignore_warning: str | None,
    scan_date: str | None = None,
    unassessed_count: int = 0,
) -> object:
    """Render the branded editorial report and return a Pillow RGB image."""
    image_mod = importlib.import_module("PIL.Image")
    image_draw_mod = importlib.import_module("PIL.ImageDraw")

    measure_image = image_mod.new("RGB", (8, 8), PAPER)
    measure = image_draw_mod.Draw(measure_image)
    fonts = _fonts()

    language = lang or "language unknown"
    meta_text = f"{language} · Amussis {package_version}"
    if scan_date:
        meta_text = f"{meta_text} · scanned {scan_date}"
    header = _layout_header(measure, fonts, project_name, meta_text)

    summary_top = header["height"] + scale(26)
    channels, summary_geometry = _layout_summary(measure, fonts, scores, summary_top)
    summary_bottom = summary_geometry["bottom"]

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
    guidance_bottom = summary_bottom + below_summary

    section_y = guidance_bottom + scale(14)
    note_lines = fit_lines(
        measure, _SECTION_NOTE, fonts["section_note"], _NOTE_MEASURE, max_lines=2
    )
    note_y = section_y + scale(24)
    note_bottom = note_y + len(note_lines) * line_step(fonts["section_note"])
    tables_y = note_bottom + scale(12)
    tables, dimensions_height = layout_dimension_tables(
        measure,
        fonts,
        active_dims,
        content_width=_CONTENT_WIDTH,
        margin=_MARGIN,
    )

    footnote_lines = _table_footnote_lines(unassessed_count, bool(tables))
    footnote_y = tables_y + dimensions_height + (scale(4) if footnote_lines else 0)
    footer_y = footnote_y + len(footnote_lines) * line_step(fonts["section_note"]) + scale(10)
    label_column = _footer_label_column(measure, fonts)
    value_x = _MARGIN + label_column + scale(12)
    value_width = _REPORT_WIDTH - _MARGIN - value_x
    scale_lines = fit_lines(
        measure, _FOOTER_SCALE, fonts["footer"], value_width, max_lines=2
    )
    warning_lines = (
        fit_lines(
            measure,
            ignore_warning,
            fonts["warning"],
            _CONTENT_WIDTH - scale(14),
            max_lines=2,
        )
        if ignore_warning
        else []
    )
    footer_text_y = footer_y + scale(12)
    if warning_lines:
        footer_text_y += len(warning_lines) * line_step(fonts["warning"]) + scale(6)
    legend_bottom = footer_text_y + len(scale_lines) * line_step(fonts["footer"])
    height = legend_bottom + scale(18)

    image = image_mod.new("RGB", (_REPORT_WIDTH, height), PAPER)
    draw = image_draw_mod.Draw(image)

    _draw_header(draw, header, fonts)
    _draw_summary(draw, channels, summary_geometry, fonts, summary_top)
    if agreement_text:
        draw.text(
            (_MARGIN, summary_bottom + scale(14)),
            agreement_text,
            font=fonts["section_note"],
            fill=MUTED,
        )
    if unmeasured:
        draw.text(
            (_MARGIN, summary_bottom + scale(14)),
            _UNMEASURED_NOTE,
            font=fonts["section_note"],
            fill=MUTED,
        )

    draw.text((_MARGIN, section_y), "Dimensions", font=fonts["section"], fill=INK)
    for index, line in enumerate(note_lines):
        draw.text(
            (_MARGIN, note_y + index * line_step(fonts["section_note"])),
            line,
            font=fonts["section_note"],
            fill=INK,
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
    for index, line in enumerate(footnote_lines):
        draw.text(
            (_MARGIN, footnote_y + index * line_step(fonts["section_note"])),
            line,
            font=fonts["section_note"],
            fill=MUTED,
        )

    draw.line(
        (_MARGIN, footer_y, _REPORT_WIDTH - _MARGIN, footer_y),
        fill=SURFACE_BORDER,
        width=_RULE_WIDTH,
    )
    if warning_lines:
        _draw_warning_line(draw, fonts, footer_y + scale(12), ignore_warning)

    legend_y = footer_text_y
    draw.text(
        (_MARGIN, legend_y), "Scale", font=fonts["footer_label"], fill=INK
    )
    for line in scale_lines:
        draw.text((value_x, legend_y), line, font=fonts["footer"], fill=INK)
        legend_y += line_step(fonts["footer"])

    return image


__all__ = ["format_scorecard"]
