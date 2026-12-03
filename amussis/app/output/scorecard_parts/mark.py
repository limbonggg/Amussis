"""Official Amussis scan-lens mark drawn with Pillow primitives."""

from __future__ import annotations

from amussis.app.output.scorecard_parts.theme import INK, TEAL

# The small-size master in assets/favicon.svg uses a 512 unit viewBox.
# Keep these values in SVG units so the Pillow scaling below is a direct
# geometric transformation rather than an eyeballed icon redraw.
_CENTER = 256.0
_APERTURE_RADIUS = 124.0
_RING_RADIUS = 150.0
_STROKE_WIDTH = 46.0
_BARS = ((-90.0, 38.0, 6.0), (-2.0, 38.0, 6.0), (86.0, 38.0, 6.0))
_BAR_X = 48.0
_BAR_RIGHT = 304.0
_HANDLE_START = (124.5, 124.5)
_HANDLE_END = (198.0, 198.0)


def _rounded_left_edge(svg_y: float, bar_y: float, height: float, radius: float) -> float:
    """Return the rounded rectangle's left boundary at one SVG y coordinate."""
    top_delta = svg_y - bar_y
    bottom_delta = (bar_y + height) - svg_y
    if top_delta < radius:
        center_y = bar_y + radius
        return (_BAR_X + radius) - (
            radius * radius - (svg_y - center_y) ** 2
        ) ** 0.5
    if bottom_delta < radius:
        center_y = bar_y + height - radius
        return (_BAR_X + radius) - (
            radius * radius - (svg_y - center_y) ** 2
        ) ** 0.5
    return _BAR_X


def draw_scan_lens(draw, box: tuple[int, int, int, int]) -> None:
    """Draw the official favicon scan-lens geometry inside square ``box``.

    The teal code rows are clipped to the aperture mathematically. Pillow has
    no clip-path primitive on an ``ImageDraw`` object, so each raster scanline
    computes the intersection of the rounded-left bar and the aperture circle.
    This preserves the unobscured aperture instead of pasting a generic
    magnifier or covering the rows with background paint.
    """
    x0, y0, x1, y1 = box
    size = x1 - x0
    factor = size / 512.0
    center_x = x0 + _CENTER * factor
    center_y = y0 + _CENTER * factor

    def nx(value: float) -> float:
        return x0 + (_CENTER + value) * factor

    def ny(value: float) -> float:
        return y0 + (_CENTER + value) * factor

    for y_pixel in range(y0, y1):
        svg_y = ((y_pixel + 0.5 - y0) / factor) - _CENTER
        if abs(svg_y) >= _APERTURE_RADIUS:
            continue
        circle_right = (_APERTURE_RADIUS**2 - svg_y * svg_y) ** 0.5
        for bar_y, bar_height, radius in _BARS:
            if not (bar_y <= svg_y < bar_y + bar_height):
                continue
            x_start = _rounded_left_edge(svg_y, bar_y, bar_height, radius)
            x_end = min(_BAR_RIGHT, circle_right)
            if x_end <= x_start:
                continue
            draw.line(
                (nx(x_start), y_pixel, nx(x_end), y_pixel),
                fill=TEAL,
                width=1,
            )

    # SVG strokes are centered on their path while Pillow strokes inward from
    # the ellipse bounding box. Use the outer radius here so the rendered rim
    # spans r=127..173 and never covers the r=124 aperture above.
    ring_outer_radius = (_RING_RADIUS + _STROKE_WIDTH / 2) * factor
    ring_width = max(1, round(_STROKE_WIDTH * factor))
    draw.ellipse(
        (
            center_x - ring_outer_radius,
            center_y - ring_outer_radius,
            center_x + ring_outer_radius,
            center_y + ring_outer_radius,
        ),
        outline=INK,
        width=ring_width,
    )

    handle_width = max(1, round(_STROKE_WIDTH * factor))
    start = (nx(_HANDLE_START[0]), ny(_HANDLE_START[1]))
    end = (nx(_HANDLE_END[0]), ny(_HANDLE_END[1]))
    draw.line((*start, *end), fill=INK, width=handle_width)
    cap_radius = handle_width / 2
    for point_x, point_y in (start, end):
        draw.ellipse(
            (
                point_x - cap_radius,
                point_y - cap_radius,
                point_x + cap_radius,
                point_y + cap_radius,
            ),
            fill=INK,
        )


__all__ = ["draw_scan_lens"]
