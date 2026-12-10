"""Language-derived review dimensions and guidance helpers."""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


def available_langs() -> list[str]:
    """Return registered language names, importing the registry lazily."""
    from amussis.languages.framework import available_langs as _available_langs

    return _available_langs()


def get_lang(lang_name: str) -> Any:
    """Return the language config, importing the registry lazily."""
    from amussis.languages.framework import get_lang as _get_lang

    return _get_lang(lang_name)


def _collect_holistic_dims_by_lang() -> dict[str, list[str]]:
    """Collect per-language holistic dimension defaults from language plugins."""
    out: dict[str, list[str]] = {}
    for lang_name in available_langs():
        dims = get_holistic_dimensions(lang_name)
        if dims:
            out[lang_name] = dims
    return out


def get_holistic_dimensions_by_lang() -> dict[str, list[str]]:
    """Return the per-language defaults, collecting them on every call."""
    return _collect_holistic_dims_by_lang()


def get_holistic_dimensions(lang_name: str) -> list[str]:
    """Return the curated holistic dimensions for *lang_name*.

    Read from the current registry rather than an import-time snapshot so a
    plugin registered after this module was imported still contributes its
    dimensions.
    """
    try:
        return list(
            getattr(get_lang(lang_name), "holistic_review_dimensions", []) or []
        )
    except (ValueError, TypeError, AttributeError, ImportError) as exc:
        logger.debug("Skipping holistic dimensions for %s: %s", lang_name, exc)
        return []


def __getattr__(name: str) -> object:
    """Resolve the public mappings lazily (PEP 562)."""
    if name == "HOLISTIC_DIMENSIONS_BY_LANG":
        return get_holistic_dimensions_by_lang()
    if name == "LANG_GUIDANCE":
        return _lang_guidance_map()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _collect_lang_guidance() -> dict[str, dict[str, object]]:
    """Collect review guidance from registered language plugins."""
    out: dict[str, dict[str, object]] = {}
    for lang_name in available_langs():
        try:
            guide = getattr(get_lang(lang_name), "review_guidance", {}) or {}
        except (ValueError, TypeError, AttributeError, ImportError) as exc:
            logger.debug("Skipping review guidance for %s: %s", lang_name, exc)
            guide = {}
        if guide:
            out[lang_name] = guide
    return out


_LANG_GUIDANCE: dict[str, dict[str, object]] | None = None


def _lang_guidance_map() -> dict[str, dict[str, object]]:
    """Return the full guidance map, collecting it on first use."""
    global _LANG_GUIDANCE
    if _LANG_GUIDANCE is None:
        _LANG_GUIDANCE = _collect_lang_guidance()
    return _LANG_GUIDANCE


def get_lang_guidance(lang_name: str) -> dict[str, object]:
    """Return language-specific review guidance from plugin configuration."""
    if _LANG_GUIDANCE is not None and lang_name in _LANG_GUIDANCE:
        return _LANG_GUIDANCE[lang_name]

    try:
        guide = getattr(get_lang(lang_name), "review_guidance", {}) or {}
    except (ImportError, ValueError, TypeError, AttributeError) as exc:
        logger.debug("Failed to load review guidance for %s: %s", lang_name, exc)
        guide = {}

    if guide and _LANG_GUIDANCE is not None:
        _LANG_GUIDANCE[lang_name] = guide
    return guide
