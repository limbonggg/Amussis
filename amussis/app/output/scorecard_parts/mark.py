"""Official Amussis scan-lens mark drawn with Pillow primitives.

The lockup metaphor is a magnifier held over a list: three teal list bars sit
fully inside the aperture, and a thin ink ring plus handle reads as the lens.
Geometry stays in SVG units (the small-size master uses a 512 viewBox) so
scaling to a Pillow box is a direct transformation.

Ring and handle strokes match the wordmark's text-stroke weight (24 units),
the bar block is optically centred in the aperture, and the bars deliberately
clear the ring on every side -- nothing is clipped by the lens.
"""

from __future__ import annotations

from amussis.app.output.scorecard_parts.theme import INK, TEAL

_CENTER = 256.0
_RING_RADIUS = 150.0
_RING_STROKE = 36.0
_APERTURE_RADIUS = _RING_RADIUS - _RING_STROKE / 2.0
# Handle offsets are relative to the mark centre: the start sits on the ring
# centreline at 45 degrees so the join is solid, the end stays inside the box.
_HANDLE_START = (85.0, 85.0)
_HANDLE_END = (184.0, 184.0)
_HANDLE_CAP = _RING_STROKE / 2.0
# (y offset from centre, width, height) for each fully-inside list bar.
_BARS = ((-52.0, 128.0, 30.0), (0.0, 128.0, 30.0), (52.0, 128.0, 30.0))
_BAR_LEFT = -64.0


def draw_scan_lens(draw, box: tuple[int, int, int, int]) -> None:
    """Draw the scan-lens lockup inside square ``box``.

    Everything outside the box is left untouched, and the whole mark is an
    exact translation of the zero-origin render.
    """
    x0, y0, x1, y1 = box
    factor = (x1 - x0) / 512.0
    center_x = x0 + _CENTER * factor
    center_y = y0 + _CENTER * factor

    def px(value: float) -> float:
        return x0 + (_CENTER + value) * factor

    def py(value: float) -> float:
        return y0 + (_CENTER + value) * factor

    # List bars: rounded rectangles fully inside the aperture, drawn first
    # so the ring can never clip them.
    for y_offset, width, height in _BARS:
        # One integer height per bar keeps every bar rasterizing
        # identically; square ends carry the report's edge language.
        height_px = max(1, round(height * factor))
        top = round(py(y_offset - height / 2.0))
        draw.rectangle(
            (
                round(px(_BAR_LEFT)),
                top,
                round(px(_BAR_LEFT + width)) - 1,
                top + height_px - 1,
            ),
            fill=TEAL,
        )

    # SVG strokes centre on their path while Pillow strokes inward from the
    # ellipse bounding box, so use the outer radius for a stroke centred on
    # _RING_RADIUS.
    ring_outer_radius = (_RING_RADIUS + _RING_STROKE / 2.0) * factor
    ring_width = max(1, round(_RING_STROKE * factor))
    draw.ellipse(
        (
            round(center_x - ring_outer_radius),
            round(center_y - ring_outer_radius),
            round(center_x + ring_outer_radius) - 1,
            round(center_y + ring_outer_radius) - 1,
        ),
        outline=INK,
        width=ring_width,
    )

    handle_width = ring_width
    start = (px(_HANDLE_START[0]), py(_HANDLE_START[1]))
    end = (px(_HANDLE_END[0]), py(_HANDLE_END[1]))
    draw.line((*start, *end), fill=INK, width=handle_width)
    cap_radius = _HANDLE_CAP * factor
    for point_x, point_y in (start, end):
        draw.ellipse(
            (
                round(point_x - cap_radius),
                round(point_y - cap_radius),
                round(point_x + cap_radius) - 1,
                round(point_y + cap_radius) - 1,
            ),
            fill=INK,
        )


__all__ = ["draw_scan_lens"]
