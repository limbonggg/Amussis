"""Review dimension definitions and system prompt (single source of truth)."""

from __future__ import annotations

from typing import Any

from amussis.intelligence.review.dimensions.data import load_dimensions

_LOADED: tuple[list[str], dict[str, Any], str] | None = None


def get_dimensions() -> tuple[list[str], dict[str, Any], str]:
    """Return the dimension payload, loading it on first use."""
    global _LOADED
    if _LOADED is None:
        _LOADED = load_dimensions()
    return _LOADED


def __getattr__(name: str) -> Any:
    """Resolve the public payload names lazily (PEP 562)."""
    if name == "DIMENSIONS":
        return get_dimensions()[0]
    if name == "DIMENSION_PROMPTS":
        return get_dimensions()[1]
    if name == "REVIEW_SYSTEM_PROMPT":
        return get_dimensions()[2]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
