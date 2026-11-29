"""Direct tests for scorecard drawing primitives."""

from __future__ import annotations

import pytest

import amussis.app.output.scorecard_parts.draw as scorecard_draw_mod


class _FakeDraw:
    def __init__(self):
        self.polygons: list[tuple[list[tuple[int, int]], str]] = []
        self.rectangles: list[tuple[tuple[int, int, int, int], str]] = []

    def polygon(self, points, fill=None):
        self.polygons.append((list(points), fill))

    def rectangle(self, box, fill=None):
        self.rectangles.append((tuple(box), fill))


def test_draw_ornament_creates_diamond_points():
    draw = _FakeDraw()
    scorecard_draw_mod.draw_ornament(draw, cx=10, cy=20, size=3, fill="red")

    assert len(draw.polygons) == 1
    points, fill = draw.polygons[0]
    assert points == [(10, 17), (13, 20), (10, 23), (7, 20)]
    assert fill == "red"


def test_draw_rule_with_ornament_draws_two_segments_and_center_mark():
    draw = _FakeDraw()
    scorecard_draw_mod.draw_rule_with_ornament(
        draw, y=30, x1=0, x2=100, cx=50, line_fill="line", ornament_fill="orn"
    )

    assert len(draw.rectangles) == 2
    assert draw.rectangles[0][1] == "line"
    assert draw.rectangles[1][1] == "line"
    assert len(draw.polygons) == 1
    assert draw.polygons[0][1] == "orn"


def test_draw_vertical_rule_with_ornament_draws_two_segments_and_center_mark():
    draw = _FakeDraw()
    scorecard_draw_mod.draw_vert_rule_with_ornament(
        draw, x=25, y1=0, y2=100, cy=50, line_fill="line", ornament_fill="orn"
    )

    assert len(draw.rectangles) == 2
    assert draw.rectangles[0][1] == "line"
    assert draw.rectangles[1][1] == "line"
    assert len(draw.polygons) == 1
    points, fill = draw.polygons[0]
    assert fill == "orn"
    assert points[0][0] == 25
    assert points[2][0] == 25

class _PanelDraw(_FakeDraw):
    """Draw stand-in for the right panel: records text, needs no real fonts."""

    def __init__(self):
        super().__init__()
        self.texts: list[tuple[str, object]] = []

    def rounded_rectangle(self, box, radius=0, fill=None, outline=None, width=1):
        return None

    def text(self, xy, text, fill=None, font=None):
        self.texts.append((text, fill))

    def textlength(self, text, font=None):
        return float(len(text) * 10)

    def textbbox(self, xy, text, font=None):
        return (0, 0, len(text) * 10, 10)

def _draw_dimension_row(monkeypatch, data: dict) -> list[tuple[str, object]]:
    monkeypatch.setattr(scorecard_draw_mod, "load_font", lambda *args, **kwargs: object())
    draw = _PanelDraw()
    scorecard_draw_mod.draw_right_panel(
        draw, [("Code quality", data)], 20, 0, 400, 0, 100
    )
    return draw.texts

@pytest.mark.parametrize(
    "score",
    [None, float("nan"), float("inf"), [], 500.0, -1.0, True],
    ids=["null", "nan", "inf", "list", "over-100", "negative", "bool"],
)
def test_draw_right_panel_renders_unreadable_score_as_na(monkeypatch, score) -> None:
    """A persisted score the panel cannot read must not crash or fake a value.

    ``data.get("score", 100)`` read the raw value: ``null`` raised TypeError,
    NaN ValueError, inf OverflowError, and a list TypeError -- all *after* the
    scan had merged and saved its state, so the traceback aborted a scan that
    had already succeeded and skipped the degraded exit-code decision.
    """
    cells = _draw_dimension_row(monkeypatch, {"score": score, "strict": score})

    assert [text for text, _fill in cells] == ["Code quality", "n/a", "n/a"]

def test_draw_right_panel_does_not_invent_a_perfect_score(monkeypatch) -> None:
    """An absent score used to default to 100 -- a perfect row nobody measured.

    ``status`` prints ``n/a`` for the same dimension, so the badge contradicted
    the dashboard it summarises.
    """
    cells = _draw_dimension_row(monkeypatch, {})

    assert [text for text, _fill in cells] == ["Code quality", "n/a", "n/a"]

def test_draw_right_panel_reads_a_numeric_string_score(monkeypatch) -> None:
    """A legacy numeric string is a measurement, not a corrupt field."""
    cells = _draw_dimension_row(monkeypatch, {"score": "85", "strict": "72.5"})

    assert [text for text, _fill in cells] == ["Code quality", "85%", "72.5%"]

def test_draw_right_panel_keeps_measured_scores(monkeypatch) -> None:
    cells = _draw_dimension_row(monkeypatch, {"score": 85.0, "strict": 72.5})

    assert [text for text, _fill in cells] == ["Code quality", "85%", "72.5%"]

def test_draw_right_panel_falls_back_to_score_when_strict_is_absent(monkeypatch) -> None:
    cells = _draw_dimension_row(monkeypatch, {"score": 85.0})

    assert [text for text, _fill in cells] == ["Code quality", "85%", "85%"]
