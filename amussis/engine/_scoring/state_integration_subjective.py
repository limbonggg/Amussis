"""Subjective-integrity helpers used by state-scoring integration."""

from __future__ import annotations


def _subjective_integrity_baseline(target: float | None) -> dict[str, object]:
    """Create baseline subjective-integrity metadata for scan/reporting output."""
    return {
        "status": "disabled",
        "target_score": None if target is None else round(float(target), 2),
        "matched_count": 0,
        "matched_dimensions": [],
        "reset_dimensions": [],
    }


def _normalize_integrity_target(
    subjective_integrity_target: float | None,
) -> float | None:
    """Normalize and clamp a subjective integrity target to [0, 100]."""
    if isinstance(subjective_integrity_target, int | float):
        return max(0.0, min(100.0, float(subjective_integrity_target)))
    return None


__all__ = [
    "_normalize_integrity_target",
    "_subjective_integrity_baseline",
]
