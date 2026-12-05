"""Shared plan constants and helpers."""

from __future__ import annotations

from amussis.engine.confidence_order import CONFIDENCE_ORDER


def is_subjective_phase(phase) -> bool:
    """Return True when a phase is subjective/review oriented."""
    label = (phase.label or "").lower()
    run_name = getattr(phase.run, "__name__", "").lower()
    return (
        "subjective" in label
        or "review" in label
        or run_name == "phase_subjective_review"
    )
