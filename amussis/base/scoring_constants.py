"""Scoring constants shared across core and engine layers."""

from __future__ import annotations

from amussis.base.enums import Confidence

CONFIDENCE_WEIGHTS = {Confidence.HIGH: 1.0, Confidence.MEDIUM: 0.7, Confidence.LOW: 0.3}

HOLISTIC_MULTIPLIER = 10.0

__all__ = [
    "CONFIDENCE_WEIGHTS",
    "HOLISTIC_MULTIPLIER",
]
