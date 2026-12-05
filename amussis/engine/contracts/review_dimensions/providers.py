"""Provider wiring for subjective-dimension metadata loading."""

from __future__ import annotations

from collections.abc import Callable

def default_load_dimensions_payload_for_lang(
    lang_name: str,
) -> tuple[list[str], dict[str, dict[str, object]], str]:
    """Load the subjective-dimension payload for one language.

    This is the only provider seam production reads:
    ``engine.contracts.review_dimensions.metadata`` calls it for language-aware
    metadata, and ``configure_subjective_dimension_providers`` substitutes it in
    tests.  The ``intelligence`` import stays lazy so this L1 module does not
    gain a module-level upward edge.
    """
    from amussis.intelligence.review.dimensions.data import (
        load_dimensions_for_lang,
    )

    return load_dimensions_for_lang(lang_name)

class SubjectiveProviderState:
    def __init__(self) -> None:
        self.load_dimensions_payload_for_lang_provider: Callable[
            [str], tuple[list[str], dict[str, dict[str, object]], str]
        ] = default_load_dimensions_payload_for_lang

PROVIDER_STATE = SubjectiveProviderState()

__all__ = [
    "PROVIDER_STATE",
    "default_load_dimensions_payload_for_lang",
]
