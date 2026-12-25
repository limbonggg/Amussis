"""Rounding a score for display without manufacturing a perfect one.

A score of 99.95 is not 100.  ``round(99.95, 1)`` says otherwise, and the
number it invents is the worst one to invent: a dimension or an overall score
printed as clean is the score nobody investigates.  Every score that reaches a
user goes through this function, so a value strictly below 100 can never
display as 100.0.

It lives in ``base`` because both sides need it: the scoring engine applies it
when it *stores* an aggregate, and the renderers apply it when they *format* a
value that was computed at display time (the tier table's ``resolved / total``).
It used to sit inside ``engine._scoring``, which left every base and app
renderer unable to reach it -- so they formatted raw floats and a tier at
9997/10000 printed ``100.0%``.
"""

from __future__ import annotations

IMPERFECT_DISPLAY_FLOOR = 99.9

def display_score(value: float) -> float:
    """Round *value* to one decimal, never rounding an imperfect score to 100.0."""
    rounded = round(value, 1)
    if value < 100.0 and rounded >= 100.0:
        return IMPERFECT_DISPLAY_FLOOR
    return rounded

def display_score_int(value: float) -> int:
    """The leading integer a score displays as: ``int(display_score(value))``.

    Truncation happens only after the one-decimal display rounding, so a
    raw 99.96 displays 99 (its displayed form is 99.9) and only an exact
    100 displays 100. Renderers must use this helper rather than truncating
    a raw float themselves, which would split 99.96's two readings.
    """
    return int(display_score(value))


def rounded_confidence(value: float, *, status: str = "full") -> float:
    """Round a coverage confidence to two decimals without inventing full.

    A confidence below 1.0 never rounds up to 1.0, and a record whose status
    is ``reduced`` is never full confidence -- a legacy payload that stored
    ``{"status": "reduced", "confidence": 1.0}`` clamps to the highest value
    below 1.0 at the same precision. A genuinely complete record (full status
    at 1.0) stays 1.0.
    """
    confidence = max(0.0, min(1.0, value))
    rounded = round(confidence, 2)
    if confidence > 0 and rounded == 0:
        rounded = 0.01
    reduced = str(status or "").strip().lower() == "reduced"
    if rounded == 1.0 and (confidence < 1.0 or reduced):
        rounded = 0.99
    return rounded


def display_delta(value: float, previous: float | None) -> float:
    """Return the score change a reader sees, from the *displayed* values.

    A delta computed from raw floats contradicts the numbers it sits between:
    99.96 → 99.94 is a stored ``-0.02``, so a line reading
    ``overall 99.9/100 (-0.1)`` sends the reader looking for a regression that
    the two displayed values do not show. Deriving the delta from the same
    rounding the values use makes the line internally consistent, and a
    ``99.96`` to ``99.99`` step stays silent instead of printing ``+0.0``.
    """
    if previous is None:
        return 0.0
    return round(display_score(value) - display_score(previous), 1)

__all__ = [
    "IMPERFECT_DISPLAY_FLOOR",
    "display_delta",
    "display_score",
    "display_score_int",
    "rounded_confidence",
]
