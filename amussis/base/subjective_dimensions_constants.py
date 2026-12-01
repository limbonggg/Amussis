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

def normalize_dimension_name(name: str) -> str:
    return "_".join(str(name).strip().lower().replace("-", "_").split())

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
