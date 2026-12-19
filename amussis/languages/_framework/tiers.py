"""Canonical integration tier classification for language plugins.

Single source of truth for classifying registered language plugins into
explicit, user-facing integration tiers derived from real plugin metadata:

- ``deep``: Dedicated language plugin (``integration_depth == "full"``) with
  a first-party custom AST/semantic detector suite (including ``Code smells``
  and multiple language-specific phases beyond shared phases).
- ``standard``: Dedicated language plugin (``integration_depth == "full"``)
  providing native extractors, dependency graph, and shared/linter phases
  without a full custom AST detector suite.
- ``adapter``: Generic linter, tree-sitter, or structural adapter plugin
  (``integration_depth != "full"``).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Literal

from amussis.languages._framework.generic_support.capabilities import (
    SHARED_PHASE_LABELS,
)

IntegrationTier = Literal["deep", "standard", "adapter"]

INTEGRATION_TIERS: tuple[IntegrationTier, ...] = ("deep", "standard", "adapter")

TIER_ORDER: dict[str, int] = {
    "deep": 0,
    "standard": 1,
    "adapter": 2,
}

TIER_DESCRIPTIONS: dict[str, str] = {
    "deep": "Full plugin with deep custom AST/semantic detectors",
    "standard": "Full plugin with native extractors, dep graph, and shared/linter phases",
    "adapter": "Generic linter, tree-sitter, or structural adapter",
}

_DEEP_MIN_CUSTOM_PHASES = 4
_DEEP_SENTINEL_PHASE = "Code smells"


def custom_phase_labels(cfg: Any) -> tuple[str, ...]:
    """Return ordered phase labels declared by *cfg* outside shared phases."""
    phases = getattr(cfg, "phases", ()) or ()
    return tuple(
        str(getattr(phase, "label", ""))
        for phase in phases
        if getattr(phase, "label", "")
        and getattr(phase, "label", "") not in SHARED_PHASE_LABELS
    )


def classify_integration_tier(cfg: Any) -> IntegrationTier:
    """Classify a language plugin config into its canonical integration tier.

    Derived strictly from plugin metadata (``integration_depth`` and declared
    custom phases), never from hardcoded language-name lists.
    """
    depth = getattr(cfg, "integration_depth", "full")
    if depth != "full":
        return "adapter"

    custom = custom_phase_labels(cfg)
    if _DEEP_SENTINEL_PHASE in custom and len(custom) >= _DEEP_MIN_CUSTOM_PHASES:
        return "deep"
    return "standard"


def summarize_tiers(configs: Iterable[Any]) -> dict[str, int]:
    """Count language configs per canonical integration tier."""
    counts: dict[str, int] = {tier: 0 for tier in INTEGRATION_TIERS}
    for cfg in configs:
        tier = classify_integration_tier(cfg)
        counts[tier] += 1
    return counts


def format_tier_summary(counts: dict[str, int]) -> str:
    """Format the concise summary footer, e.g. ``31 languages: 3 deep · 5 standard · 23 adapters``."""
    deep = counts.get("deep", 0)
    standard = counts.get("standard", 0)
    adapter = counts.get("adapter", 0)
    total = deep + standard + adapter
    lang_word = "language" if total == 1 else "languages"
    adapter_word = "adapter" if adapter == 1 else "adapters"
    return (
        f"{total} {lang_word}: "
        f"{deep} deep \u00b7 {standard} standard \u00b7 {adapter} {adapter_word}"
    )


__all__ = [
    "INTEGRATION_TIERS",
    "IntegrationTier",
    "TIER_DESCRIPTIONS",
    "TIER_ORDER",
    "classify_integration_tier",
    "custom_phase_labels",
    "format_tier_summary",
    "summarize_tiers",
]
