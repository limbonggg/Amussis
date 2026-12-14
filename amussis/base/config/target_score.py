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
    _state: object, *, config: Mapping[str, Any] | None = None
) -> float:
    """Resolve the effective target strict score from operator config.

    Resolution order (first hit wins):

    1. explicit *config* carrying ``target_strict_score`` (operator config.json)
    2. the operator config file, via the containment-checked
       :func:`operator_scope_overrides` seam
    3. :data:`DEFAULT_TARGET_STRICT_SCORE`

    *_state* is accepted for call-site compatibility and is deliberately
    never read. The state file lives inside the scanned tree, so any value
    persisted there — including the derived
    ``subjective_integrity.target_score`` scan writes — is repo-writable:
    honouring it would let the scanned repository lower its own strict
    gate with no operator attestation. ``state["config"]`` is likewise
    never read. Callers should thread the operator config (the command
    runtime's effective config) through ``config``; step 2 exists for
    context-less engine surfaces (queue builders, plan rendering) so an
    honest operator's configured target still gates there instead of
    silently falling back to the default.
    """
    if isinstance(config, Mapping) and "target_strict_score" in config:
        return target_strict_score_from_config(config)
    from .operator import operator_scope_overrides

    overrides = operator_scope_overrides()
    if "target_strict_score" in overrides:
        return target_strict_score_from_config(overrides)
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
