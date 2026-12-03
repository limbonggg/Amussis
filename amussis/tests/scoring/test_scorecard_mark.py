"""Pixel-geometry tests for the official Amussis scan lens."""

from __future__ import annotations

import pytest

pytest.importorskip("PIL.Image")

from PIL import Image, ImageDraw

from amussis.app.output.scorecard_parts.mark import draw_scan_lens
from amussis.app.output.scorecard_parts.theme import INK, PAPER, TEAL


def _render_lens(box=(0, 0, 512, 512), canvas_size=(512, 512)):
    image = Image.new("RGB", canvas_size, PAPER)
    draw = ImageDraw.Draw(image)
    draw_scan_lens(draw, box)
    return image


def _row(image, y: int) -> list[tuple[int, int, int]]:
    return [image.getpixel((x, y)) for x in range(image.width)]


def _runs(row: list[tuple[int, int, int]], color) -> list[tuple[int, int]]:
    runs = []
    start = None
    for x, pixel in enumerate(row):
        if pixel == color and start is None:
            start = x
        elif pixel != color and start is not None:
            runs.append((start, x - 1))
            start = None
    if start is not None:
        runs.append((start, len(row) - 1))
    return runs


def _teal_span(image, y: int) -> tuple[int, int]:
    xs = [x for x, pixel in enumerate(_row(image, y)) if pixel == TEAL]
    assert xs, f"no teal scan bar on row {y}"
    return min(xs), max(xs)


def test_scan_lens_ring_is_centered_and_leaves_the_aperture_unobscured() -> None:
    """The SVG r=150/stroke=46 ring spans r=127..173, outside aperture r=124."""
    image = _render_lens()

    # On the horizontal center row the middle teal bar reaches the aperture's
    # right chord at SVG x=124 (device x=380). The centered ring must not
    # cover it: its inner edge is SVG x=127 (device x=383), leaving paper
    # between aperture and rim. Pillow strokes inward from its bbox, so this
    # catches the smaller r=150 bbox defect directly.
    y = 256
    row = _row(image, y)
    teal_xs = [x for x, pixel in enumerate(row) if pixel == TEAL]
    assert teal_xs, "the middle clipped teal bar must be present"
    last_teal_x = max(teal_xs)
    positive_ring_xs = [
        x for x, pixel in enumerate(row) if pixel == INK and x > 256 + 100
    ]
    assert positive_ring_xs, "the scan-lens ring must cross the center row"
    first_ring_x = min(positive_ring_xs)
    assert first_ring_x > last_teal_x
    assert first_ring_x - last_teal_x >= 3
    assert all(row[x] == PAPER for x in range(last_teal_x + 1, first_ring_x))

    outer_radius = max(positive_ring_xs) - 256
    assert 170 <= outer_radius <= 175


def test_scan_lens_ring_stroke_matches_official_width_and_inner_radius() -> None:
    """At 512 units the positive horizontal rim is one contiguous 46-unit stroke."""
    image = _render_lens()
    row = _row(image, 256)
    positive_runs = [
        run for run in _runs(row, INK) if run[0] > 256 + 100
    ]
    assert len(positive_runs) == 1
    start, end = positive_runs[0]

    inner_radius = start - 256
    outer_radius = end - 256
    stroke_width = end - start + 1
    assert inner_radius in (127, 128, 129)
    assert outer_radius in (172, 173, 174)
    assert 44 <= stroke_width <= 48
    assert outer_radius - inner_radius + 1 == stroke_width


def test_scan_lens_bars_have_rounded_left_edges() -> None:
    """The middle bar's left edge is flat in the middle and inset at both caps."""
    image = _render_lens()
    plateau_lefts = [(_teal_span(image, y))[0] for y in range(260, 278)]
    assert len(set(plateau_lefts)) == 1
    center_left = plateau_lefts[0]

    top_left, _right = _teal_span(image, 254)
    bottom_left, _right = _teal_span(image, 291)
    assert top_left - center_left >= 2
    assert bottom_left - center_left >= 2


def test_scan_lens_honors_nonzero_box_origin_and_clearspace() -> None:
    """A translated box is an exact translation, with no ink left outside it."""
    zero_origin = _render_lens()
    box = (30, 40, 542, 552)
    offset = _render_lens(box=box, canvas_size=(600, 600))

    assert offset.crop(box).tobytes() == zero_origin.tobytes()

    raw = offset.tobytes()
    nonpaper = []
    for index in range(0, len(raw), 3):
        if tuple(raw[index : index + 3]) != PAPER:
            pixel = index // 3
            nonpaper.append((pixel % offset.width, pixel // offset.width))
    assert nonpaper
    x0, y0, x1, y1 = box
    assert min(x for x, _y in nonpaper) >= x0
    assert min(y for _x, y in nonpaper) >= y0
    assert max(x for x, _y in nonpaper) < x1
    assert max(y for _x, y in nonpaper) < y1
