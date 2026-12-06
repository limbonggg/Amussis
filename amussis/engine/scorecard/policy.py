"""Scorecard dimension ordering and language policy constants."""

from __future__ import annotations

SCORECARD_MAX_DIMENSIONS = 20
DEFAULT_ELEGANCE_COMPONENTS: tuple[str, ...] = (
    "High elegance",
    "Mid elegance",
    "Low elegance",
)
ELEGANCE_COMPONENTS_BY_LANG: dict[str, tuple[str, ...]] = {
    "python": DEFAULT_ELEGANCE_COMPONENTS,
    "typescript": DEFAULT_ELEGANCE_COMPONENTS,
    "csharp": DEFAULT_ELEGANCE_COMPONENTS,
}

SUBJECTIVE_SCORECARD_ORDER_DEFAULT: tuple[str, ...] = (
    "Elegance",
    "Abstraction fit",
    "Error consistency",
    "AI generated debt",
    "Cross-module arch",
    "Convention drift",
    "Dep health",
    "Test strategy",
    "Structure nav",
    "Design coherence",
    "API coherence",
    "Auth consistency",
    "Stale migration",
    "Init coupling",
    "Naming quality",
    "Logic clarity",
    "Type safety",
    "Contracts",
)
_MECHANICAL_SCORECARD_DIMENSIONS: tuple[str, ...] = (
    "File health",
    "Code quality",
    "Duplication",
    "Test health",
    "Security",
)


def _compose_scorecard_dimensions(subjective_order: tuple[str, ...]) -> tuple[str, ...]:
    merged: list[str] = []
    for name in (*_MECHANICAL_SCORECARD_DIMENSIONS, *subjective_order):
        if name not in merged:
            merged.append(name)
    return tuple(merged[:SCORECARD_MAX_DIMENSIONS])


# Single source of truth for each language's dimension order: the mechanical
# prefix followed by that language's subjective priority. Callers that need
# only the subjective tail read it through ``subjective_scorecard_order``.
_SCORECARD_DIMENSIONS_BY_LANG: dict[str, tuple[str, ...]] = {
    "python": _compose_scorecard_dimensions(
        (
            "Elegance",
            "Abstraction fit",
            "Error consistency",
            "AI generated debt",
            "Cross-module arch",
            "Convention drift",
            "Dep health",
            "Test strategy",
            "Structure nav",
            "Design coherence",
        )
    ),
    "typescript": _compose_scorecard_dimensions(
        (
            "Elegance",
            "Abstraction fit",
            "Error consistency",
            "AI generated debt",
            "Cross-module arch",
            "Convention drift",
            "API coherence",
            "Auth consistency",
            "Stale migration",
            "Structure nav",
            "Design coherence",
        )
    ),
    "csharp": _compose_scorecard_dimensions(
        (
            "Elegance",
            "Abstraction fit",
            "Error consistency",
            "AI generated debt",
            "Cross-module arch",
            "Convention drift",
            "API coherence",
            "Auth consistency",
            "Stale migration",
            "Structure nav",
            "Design coherence",
        )
    ),
}


def subjective_scorecard_order(lang_key: str | None) -> tuple[str, ...]:
    """Return the subjective priority order defined for *lang_key*.

    The composed per-language table is the only per-language dimension-order
    source; unknown languages fall back to the default order.
    """
    composed = _SCORECARD_DIMENSIONS_BY_LANG.get(lang_key or "")
    if composed is None:
        return SUBJECTIVE_SCORECARD_ORDER_DEFAULT
    return tuple(
        name for name in composed if name not in _MECHANICAL_SCORECARD_DIMENSIONS
    )


__all__ = [
    "DEFAULT_ELEGANCE_COMPONENTS",
    "ELEGANCE_COMPONENTS_BY_LANG",
    "_MECHANICAL_SCORECARD_DIMENSIONS",
    "_SCORECARD_DIMENSIONS_BY_LANG",
    "SCORECARD_MAX_DIMENSIONS",
    "SUBJECTIVE_SCORECARD_ORDER_DEFAULT",
    "subjective_scorecard_order",
]
