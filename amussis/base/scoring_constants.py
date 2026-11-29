"""Scoring constants shared across core and engine layers."""

from __future__ import annotations

from amussis.base.enums import Confidence

CONFIDENCE_WEIGHTS = {Confidence.HIGH: 1.0, Confidence.MEDIUM: 0.7, Confidence.LOW: 0.3}

# Holistic review weight: findings whose detail carries ``holistic=True``.
#
# This is a display/priority weight, not a score weight. It ranks work on the
# one surface that orders it -- the issue list (``base/output/issues.py``) --
# because a whole-codebase finding is worth more attention than a single-file
# one.
#
# It must never be applied to a score. A detector's numerator is counted in
# that detector's own denominator unit: one check, which is one file for
# file-count detectors and that file's loc weight for loc-weighted ones. A
# holistic finding names no file, so there is no denominator unit for a 10x
# multiple to divide into; charging it anyway (``_scoring/detection.py`` once
# did) let one finding consume ten checks out of a pool that never held ten of
# them and zero its whole dimension. Review findings are scored through the
# subjective assessment channel instead, and the ``review``/``concerns``
# detectors are excluded from detection scoring.
HOLISTIC_MULTIPLIER = 10.0

__all__ = [
    "CONFIDENCE_WEIGHTS",
    "HOLISTIC_MULTIPLIER",
]
