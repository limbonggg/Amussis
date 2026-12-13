"""Target strict-score normalization helpers.

Split out of :mod:`amussis.base.config.schema` so the schema census
can grow without this module following it past its size ratchet.
``schema.py`` re-exports every name below, so the constants and
helpers keep one identity wherever they are imported from.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from amussis.base.text_utils import is_numeric

logger = logging.getLogger("amussis.base.config.schema")  # identity kept from schema.py

MIN_TARGET_STRICT_SCORE = 0
MAX_TARGET_STRICT_SCORE = 100
DEFAULT_TARGET_STRICT_SCORE: float = 85.0


def _coerce_target_strict_score(value: object) -> tuple[int, bool]:
    """Coerce target strict score and report whether it is in range."""
    try:
        if isinstance(value, bool):
            parsed = int(value)
        elif isinstance(value, (str, bytes, int, float)):
            parsed = int(value)
        else:
            if value is not None:
                logger.debug(
                    "Discarding target_strict_score value %r: unsupported type %s; "
                    "falling back to %r",
                    value,
                    type(value).__name__,
                    MIN_TARGET_STRICT_SCORE,
                )
            return MIN_TARGET_STRICT_SCORE, False
    except (TypeError, ValueError):
        logger.debug(
            "Discarding target_strict_score value %r: not coercible to int; "
            "falling back to %r",
            value,
            MIN_TARGET_STRICT_SCORE,
        )
        return MIN_TARGET_STRICT_SCORE, False
    valid = MIN_TARGET_STRICT_SCORE <= parsed <= MAX_TARGET_STRICT_SCORE
    return parsed, valid


def coerce_target_score(
    value: object, *, fallback: float = DEFAULT_TARGET_STRICT_SCORE
) -> float:
    """Normalize target score-like values to a safe [0, 100] float."""
    if isinstance(fallback, bool):
        fallback_value = DEFAULT_TARGET_STRICT_SCORE
    elif isinstance(fallback, int):
        fallback_value = float(max(0, min(100, fallback)))
    elif is_numeric(fallback):
        fallback_value = float(fallback)
    else:
        fallback_value = DEFAULT_TARGET_STRICT_SCORE

    if isinstance(value, bool):
        logger.debug(
            "Discarding target_strict_score value %r: bool is not a score; "
            "falling back to %r",
            value,
            fallback_value,
        )
        parsed = fallback_value
    elif isinstance(value, int):
        return float(max(0, min(100, value)))
    elif is_numeric(value):
        parsed = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            parsed = fallback_value
        else:
            try:
                parsed = float(text)
            except ValueError:
                logger.debug(
                    "Discarding target_strict_score value %r: not numeric; "
                    "falling back to %r",
                    value,
                    fallback_value,
                )
                parsed = fallback_value
    else:
        if value is not None:
            logger.debug(
                "Discarding target_strict_score value %r: unsupported type %s; "
                "falling back to %r",
                value,
                type(value).__name__,
                fallback_value,
            )
        parsed = fallback_value
    return max(0.0, min(100.0, parsed))


def target_strict_score_from_config(
    config: Mapping[str, Any] | None,
    *,
    fallback: float = DEFAULT_TARGET_STRICT_SCORE,
) -> float:
    """Read and normalize target strict score from config."""
    if isinstance(config, Mapping):
        raw = config.get("target_strict_score", fallback)
    else:
        raw = fallback
    return coerce_target_score(raw, fallback=fallback)


def target_strict_for_state(
    state: object, *, config: Mapping[str, Any] | None = None
) -> float:
    """Resolve the effective target strict score for a state payload.

    Resolution order (first hit wins):

    1. explicit *config* carrying ``target_strict_score`` (operator config.json)
    2. ``state["subjective_integrity"]["target_score"]`` — the derived value
       scan keeps in sync, and the only target that survives config migration
    3. :data:`DEFAULT_TARGET_STRICT_SCORE`

    ``state["config"]`` is never read: migration deletes that key from state
    files, so a reader falling back to it would silently drop the operator's
    configured target.
    """
    if isinstance(config, Mapping) and "target_strict_score" in config:
        return target_strict_score_from_config(config)

    integrity = state.get("subjective_integrity") if isinstance(state, dict) else None
    if isinstance(integrity, dict):
        raw_target = integrity.get("target_score")
        if isinstance(raw_target, (int, float)) and is_numeric(raw_target):
            return max(0.0, min(100.0, float(raw_target)))
    return DEFAULT_TARGET_STRICT_SCORE


__all__ = [
    "DEFAULT_TARGET_STRICT_SCORE",
    "MAX_TARGET_STRICT_SCORE",
    "MIN_TARGET_STRICT_SCORE",
    "_coerce_target_strict_score",
    "coerce_target_score",
    "target_strict_for_state",
    "target_strict_score_from_config",
]
