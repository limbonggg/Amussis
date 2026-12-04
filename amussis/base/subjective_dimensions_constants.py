"""Legacy subjective-dimension constants and name helpers."""

from __future__ import annotations

from amussis.base.subjective_dimension_catalog import (
    DISPLAY_NAMES,
    RESET_ON_SCAN_DIMENSIONS,
    SUBJECTIVE_WEIGHTS_BY_DISPLAY,
    build_weight_by_dimension,
)

LEGACY_DISPLAY_NAMES: dict[str, str] = DISPLAY_NAMES

LEGACY_SUBJECTIVE_WEIGHTS_BY_DISPLAY: dict[str, float] = SUBJECTIVE_WEIGHTS_BY_DISPLAY

LEGACY_RESET_ON_SCAN_DIMENSIONS: frozenset[str] = RESET_ON_SCAN_DIMENSIONS

LEGACY_WEIGHT_BY_DIMENSION: dict[str, float] = build_weight_by_dimension()

def normalize_dimension_name(name: object) -> str:
    """Canonical snake_case form of a dimension key.

    Strings strip, lowercase, hyphens become underscores and runs of
    whitespace collapse to single underscores. A dimension key is a string,
    so a non-string input has no canonical name and reads as absent: it is
    never stringified into one (``None`` must not become ``"none"``). Scoring
    used to carry a private copy of this canonicalization that already had the
    same non-string rule; both sites now share this one helper.
    """
    if not isinstance(name, str):
        return ""
    return "_".join(name.strip().lower().replace("-", "_").split())

def title_display_name(dimension_key: str) -> str:
    return dimension_key.replace("_", " ").title()

def normalize_lang_name(lang_name: str | None) -> str | None:
    if not isinstance(lang_name, str):
        return None
    cleaned = lang_name.strip().lower()
    return cleaned or None

__all__ = [
    "DISPLAY_NAMES",
    "LEGACY_DISPLAY_NAMES",
    "LEGACY_RESET_ON_SCAN_DIMENSIONS",
    "LEGACY_WEIGHT_BY_DIMENSION",
    "normalize_dimension_name",
    "normalize_lang_name",
    "title_display_name",
]
