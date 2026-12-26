"""Branch-order and bool-guard contracts for strict target progress lines."""

from __future__ import annotations

from amussis.app.commands.helpers.rendering import format_strict_target_progress


def test_below_target_with_open_blockers_keeps_below_target_verdict():
    lines, target, gap = format_strict_target_progress(
        {"target": 90.0, "current": 80.0, "blocking_open": 2, "warning": None}
    )

    assert target == 90.0
    assert gap == 10.0
    assert lines[-1] == (
        "  Strict target: 90.0/100 · currently 80.0/100 (10.0 below target)",
        "yellow",
    )


def test_on_target_with_open_blockers_omits_on_target_verdict():
    lines, target, gap = format_strict_target_progress(
        {"target": 80.0, "current": 80.0, "blocking_open": 1, "warning": None}
    )

    assert target == 80.0
    assert gap == 0.0
    assert lines[-1] == (
        "  Strict target: 80.0/100 · currently 80.0/100",
        "yellow",
    )
    assert all("on target" not in text for text, _color in lines)


def test_bool_target_is_not_treated_as_a_number():
    lines, target, gap = format_strict_target_progress(
        {"target": True, "current": 100, "warning": None}
    )

    assert lines == []
    assert target is None
    assert gap is None


def test_bool_current_is_not_treated_as_a_number():
    lines, target, gap = format_strict_target_progress(
        {"target": 85.0, "current": True, "warning": None}
    )

    assert target == 85.0
    assert gap is None
    assert lines == [
        ("  Strict target: 85.0/100 · current strict score unavailable", "dim")
    ]


def test_bool_blocking_open_is_not_counted_as_a_blocker():
    lines, target, gap = format_strict_target_progress(
        {"target": 85.0, "current": 90.0, "blocking_open": True, "warning": None}
    )

    assert target == 85.0
    assert gap == -5.0
    assert lines == [
        (
            "  Strict target: 85.0/100 · currently 90.0/100 (5.0 above target)",
            "green",
        )
    ]
