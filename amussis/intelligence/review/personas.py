"""Persona rotation for parallel review batches."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Persona:
    """Reviewer attention bias for a batch prompt."""

    name: str
    bias: str
    key_question: str


PERSONAS: tuple[Persona, ...] = (
    Persona(
        name="Pragmatist",
        bias="Simplicity over cleverness and unnecessary ceremony",
        key_question="Would a new team member understand this in 30 seconds?",
    ),
    Persona(
        name="Architect",
        bias="Boundaries, coupling, API surface consistency, and layer discipline",
        key_question="Does this respect the system's structural contracts?",
    ),
    Persona(
        name="Bug Hunter",
        bias="Edge cases, races, missing awaits, error swallowing, and null handling",
        key_question="What fails under edge cases or concurrent access?",
    ),
    Persona(
        name="Migrator",
        bias="Deprecated patterns, half-migrated code, stale shims, and dual-path confusion",
        key_question="What should have been cleaned up already?",
    ),
)


# RV-P2-5: personas are assigned by dimension family, not round-robin
# unrelated to risk. A security dimension gets the Bug Hunter's edge-case
# attention; an architecture dimension gets the Architect. Unknown
# dimensions fall back to the Pragmatist (the neutral lens).
_DIMENSION_PERSONA_FAMILIES: dict[str, Persona] = {}


def _persona(name: str) -> Persona:
    return next(p for p in PERSONAS if p.name == name)


def _register_family(persona_name: str, dimensions: tuple[str, ...]) -> None:
    for dimension in dimensions:
        _DIMENSION_PERSONA_FAMILIES[dimension] = _persona(persona_name)


_register_family(
    "Bug Hunter",
    (
        "authorization_consistency",
        "error_consistency",
        "security_posture",
        "concurrent_safety",
        "thread_safety",
    ),
)
_register_family(
    "Architect",
    (
        "cross_module_architecture",
        "dependency_health",
        "api_surface_coherence",
        "package_organization",
        "initialization_coupling",
        "design_coherence",
        "abstraction_fitness",
        "contract_coherence",
    ),
)
_register_family(
    "Migrator",
    (
        "incomplete_migration",
        "ai_generated_debt",
        "convention_outlier",
    ),
)
_register_family(
    "Pragmatist",
    (
        "naming_quality",
        "low_level_elegance",
        "logic_clarity",
        "type_safety",
        "test_strategy",
        "high_level_elegance",
        "mid_level_elegance",
    ),
)


def persona_for_dimension(dimension: str) -> Persona:
    """Return the family persona for *dimension* (Pragmatist fallback)."""
    key = str(dimension or "").strip().lower().replace("-", "_").replace(" ", "_")
    return _DIMENSION_PERSONA_FAMILIES.get(key, _persona("Pragmatist"))


def assign_personas(batch_count: int) -> list[Persona]:
    """Return round-robin persona assignments for *batch_count* batches.

    Kept for callers that only know a count; batch construction prefers
    :func:`persona_for_dimension` (RV-P2-5).
    """
    if batch_count <= 0:
        return []
    return [PERSONAS[index % len(PERSONAS)] for index in range(batch_count)]


def resolve_persona(name: str) -> Persona | None:
    normalized = name.strip().lower()
    if not normalized:
        return None
    return next((persona for persona in PERSONAS if persona.name.lower() == normalized), None)


def format_persona_block(persona: Persona | None) -> str:
    """Render prompt guidance for *persona* without changing scoring rules."""
    if persona is None:
        return ""
    return (
        f"REVIEWER PERSONA: {persona.name}\n"
        f"Attention bias: {persona.bias}\n"
        f"Key question: {persona.key_question}\n\n"
        "The persona biases where you spend attention, not the scoring rules. "
        "Apply the same evidence and confidence thresholds as every other batch.\n"
    )


__all__ = [
    "PERSONAS",
    "Persona",
    "assign_personas",
    "format_persona_block",
    "persona_for_dimension",
    "resolve_persona",
]
