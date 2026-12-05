"""Dimension selection policy for review preparation.

This module exists to keep precedence rules explicit and centralized.
"""

from __future__ import annotations

from amussis.intelligence.review.dimensions.holistic import get_dimensions
from amussis.intelligence.review.dimensions.lang import get_holistic_dimensions


def _non_empty(values: list[str] | None) -> list[str] | None:
    """Return ``values`` only when it is a non-empty list."""
    if values and isinstance(values, list):
        return values
    return None


def resolve_dimensions(
    *,
    cli_dimensions: list[str] | None,
    lang_name: str | None = None,
    default_dimensions: list[str] | None = None,
) -> list[str]:
    """Resolve review dimensions using a single precedence policy.

    Precedence (highest to lowest):
    1) CLI ``--dimensions``
    2) Language-curated defaults (if *lang_name* provided)
    3) Caller-supplied *default_dimensions*
    4) Global defaults from ``dimensions.json``
    """
    lang_dims = (
        _non_empty(get_holistic_dimensions(lang_name))
        if lang_name
        else None
    )
    return list(
        _non_empty(cli_dimensions)
        or lang_dims
        or _non_empty(default_dimensions)
        or get_dimensions()[0]
    )
