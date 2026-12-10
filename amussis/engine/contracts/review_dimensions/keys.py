"""Subjective-dimension key normalization shared across layers.

``metadata`` owns the display names, and the product review-data payload owns
the weights and reset-on-scan flags; this module owns the canonical key
normalization so two spellings of the same dimension cannot score differently
depending on which layer saw them.
"""

from __future__ import annotations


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
    "normalize_dimension_name",
    "normalize_lang_name",
    "title_display_name",
]
