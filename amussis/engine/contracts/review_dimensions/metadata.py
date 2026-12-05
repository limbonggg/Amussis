"""Subjective-dimension metadata API built on the product dimension payload.

This is the real home of the metadata helpers that used to live in the
expired ``subjective_dimensions`` compatibility shim: cached metadata
loaders, per-language merging through the provider seam, and the
accessors consumed by scoring, review phases, and scan reset.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache

from amussis.engine.contracts.review_dimensions.keys import (
    normalize_dimension_name as _normalize_dimension_name,
)
from amussis.engine.contracts.review_dimensions.keys import (
    normalize_lang_name as _normalize_lang_name,
)
from amussis.engine.contracts.review_dimensions.keys import (
    title_display_name as _title_display_name,
)
from amussis.engine.contracts.review_dimensions.merge import (
    extract_prompt_meta,
    merge_dimension_meta,
)
from amussis.engine.contracts.review_dimensions.providers import (
    PROVIDER_STATE,
    default_load_dimensions_payload_for_lang,
)
from amussis.base.text_utils import is_numeric

DISPLAY_NAMES: dict[str, str] = {
    "cross_module_architecture": "Cross-module arch",
    "initialization_coupling": "Init coupling",
    "convention_outlier": "Convention drift",
    "error_consistency": "Error consistency",
    "abstraction_fitness": "Abstraction fit",
    "dependency_health": "Dep health",
    "test_strategy": "Test strategy",
    "api_surface_coherence": "API coherence",
    "authorization_consistency": "Auth consistency",
    "ai_generated_debt": "AI generated debt",
    "incomplete_migration": "Stale migration",
    "package_organization": "Structure nav",
    "high_level_elegance": "High elegance",
    "mid_level_elegance": "Mid elegance",
    "low_level_elegance": "Low elegance",
    "design_coherence": "Design coherence",
    "naming_quality": "Naming quality",
    "logic_clarity": "Logic clarity",
    "type_safety": "Type safety",
    "contract_coherence": "Contracts",
}


def _clear_subjective_dimension_caches() -> None:
    load_subjective_dimension_metadata.cache_clear()
    load_subjective_dimension_metadata_for_lang.cache_clear()


def configure_subjective_dimension_providers(
    *,
    load_dimensions_payload_for_lang_provider: Callable | None = None,
) -> None:
    """Compatibility bridge for provider wiring callers.

    The shared metadata registry stays payload-driven, but we still persist the
    language-aware provider override into provider state so callsites/tests that
    configure providers are not silently ignored.
    """
    if load_dimensions_payload_for_lang_provider is not None:
        PROVIDER_STATE.load_dimensions_payload_for_lang_provider = (
            load_dimensions_payload_for_lang_provider
        )
    _clear_subjective_dimension_caches()


def reset_subjective_dimension_providers() -> None:
    """Reset provider state back to the default callable."""
    PROVIDER_STATE.load_dimensions_payload_for_lang_provider = (
        default_load_dimensions_payload_for_lang
    )
    _clear_subjective_dimension_caches()


def default_dimension_keys() -> tuple[str, ...]:
    """Return canonical default subjective dimension keys."""
    return tuple(sorted(DISPLAY_NAMES.keys()))


def default_dimension_keys_for_lang(lang_name: str | None) -> tuple[str, ...]:
    """Return the enabled-by-default subjective dimension keys for one language."""
    normalized_lang = _normalize_lang_name(lang_name)
    if normalized_lang is None:
        return default_dimension_keys()
    metadata = load_subjective_dimension_metadata_for_lang(normalized_lang)
    return tuple(
        sorted(
            dim
            for dim, payload in metadata.items()
            if bool(payload.get("enabled_by_default", False))
        )
    )


def _build_metadata_registry() -> dict[str, dict[str, object]]:
    dimensions, prompts, _system_prompt = default_load_dimensions_payload_for_lang("")
    out: dict[str, dict[str, object]] = {}
    for dim in dimensions:
        meta = extract_prompt_meta(prompts.get(dim))
        out[dim] = {
            "display_name": DISPLAY_NAMES.get(dim, _title_display_name(dim)),
            "weight": meta.get("weight", 1.0),
            "enabled_by_default": True,
            "reset_on_scan": bool(meta.get("reset_on_scan", True)),
        }
    return out


def _merge_lang_metadata(
    metadata: dict[str, dict[str, object]],
    *,
    lang_name: str,
) -> dict[str, dict[str, object]]:
    try:
        dimensions, prompts, _system_prompt = (
            PROVIDER_STATE.load_dimensions_payload_for_lang_provider(lang_name)
        )
    except (ImportError, ValueError, TypeError, RuntimeError):
        return metadata
    for payload in metadata.values():
        payload["enabled_by_default"] = False
    merge_dimension_meta(
        metadata,
        dimensions=dimensions,
        prompts=prompts,
        override_existing=True,
    )
    return metadata


@lru_cache(maxsize=1)
def load_subjective_dimension_metadata() -> dict[str, dict[str, object]]:
    """Return canonical subjective metadata map."""
    return _build_metadata_registry()


@lru_cache(maxsize=16)
def load_subjective_dimension_metadata_for_lang(
    lang_name: str | None,
) -> dict[str, dict[str, object]]:
    """Return canonical metadata for a language."""
    normalized_lang = _normalize_lang_name(lang_name)
    metadata = _build_metadata_registry()
    if normalized_lang is None:
        return metadata
    return _merge_lang_metadata(metadata, lang_name=normalized_lang)


def _metadata_registry(lang_name: str | None) -> dict[str, dict[str, object]]:
    if _normalize_lang_name(lang_name) is None:
        return load_subjective_dimension_metadata()
    return load_subjective_dimension_metadata_for_lang(lang_name)


def get_dimension_metadata(
    dimension_name: str, *, lang_name: str | None = None,
) -> dict[str, object]:
    """Return metadata for one dimension key (with sane defaults)."""
    dim = _normalize_dimension_name(dimension_name)
    all_meta = _metadata_registry(lang_name)
    payload = dict(all_meta.get(dim, {}))
    payload.setdefault("display_name", _title_display_name(dim))
    payload.setdefault("weight", 1.0)
    payload.setdefault("enabled_by_default", False)
    payload.setdefault("reset_on_scan", True)
    return payload


def dimension_display_name(dimension_name: str, *, lang_name: str | None = None) -> str:
    meta = get_dimension_metadata(dimension_name, lang_name=lang_name)
    return str(meta.get("display_name", _title_display_name(dimension_name)))


def dimension_weight(dimension_name: str, *, lang_name: str | None = None) -> float:
    meta = get_dimension_metadata(dimension_name, lang_name=lang_name)
    raw = meta.get("weight", 1.0)
    if is_numeric(raw):
        return max(0.0, float(raw))
    return 1.0


def default_display_names_map(*, lang_name: str | None = None) -> dict[str, str]:
    """Display-name map for default subjective dimensions."""
    out: dict[str, str] = {}
    for dim, payload in _metadata_registry(lang_name).items():
        if not bool(payload.get("enabled_by_default", False)):
            continue
        out[dim] = str(payload.get("display_name", _title_display_name(dim)))
    return out


def resettable_default_dimensions(*, lang_name: str | None = None) -> tuple[str, ...]:
    """Default subjective dimensions that should be reset by scan reset."""
    out = []
    for dim, payload in _metadata_registry(lang_name).items():
        if not bool(payload.get("enabled_by_default", False)):
            continue
        if not bool(payload.get("reset_on_scan", True)):
            continue
        out.append(dim)
    return tuple(sorted(set(out)))


__all__ = [
    "DISPLAY_NAMES",
    "configure_subjective_dimension_providers",
    "default_dimension_keys",
    "default_dimension_keys_for_lang",
    "default_display_names_map",
    "dimension_display_name",
    "dimension_weight",
    "get_dimension_metadata",
    "load_subjective_dimension_metadata",
    "load_subjective_dimension_metadata_for_lang",
    "reset_subjective_dimension_providers",
    "resettable_default_dimensions",
]
