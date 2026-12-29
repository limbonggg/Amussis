"""Pure helper functions for holistic review batch builders."""

from __future__ import annotations

from typing import Any

_EVIDENCE_KEYS = (
    "evidence_files",
    "evidence_collector",
    "evidence_files_truncated",
    "evidence_collector_error",
)


def _dimension_batch(dimension: str) -> dict[str, object]:
    return {
        "name": dimension,
        "dimensions": [dimension],
        "why": f"{dimension} review",
    }


def _valid_dimensions(dimensions: list[str]) -> list[str]:
    valid: list[str] = []
    for dimension in dimensions:
        if isinstance(dimension, str) and dimension:
            valid.append(dimension)
    return valid


def _batch_selected_dimensions(
    batch: dict, selected_set: set[str]
) -> list[str]:
    return [dim for dim in batch.get("dimensions", []) if dim in selected_set]


def _evidence_target_dimension(batch: dict) -> str | None:
    if any(key in batch for key in _EVIDENCE_KEYS):
        return None
    dimensions = batch.get("dimensions")
    if not isinstance(dimensions, list) or len(dimensions) != 1:
        return None
    dimension = dimensions[0]
    if not isinstance(dimension, str):
        return None
    return dimension


def _protected_set(
    protected_by_dimension: dict[str, set[str]] | None, dimension: str
) -> set[str] | None:
    if not protected_by_dimension:
        return None
    return protected_by_dimension.get(dimension)


def _prioritize_protected(
    ranked: list, protected: set[str] | None
) -> list:
    if not protected:
        return ranked
    # Stable partition in rank order: protected pool members first, then
    # the rest. Files outside the pool are ignored — protection reorders,
    # never invents.
    return [item for item in ranked if item in protected] + [
        item for item in ranked if item not in protected
    ]


def _concern_types(concerns: list) -> list[str]:
    return sorted({concern.type for concern in concerns if concern.type})


def _concern_evidence(concern: Any) -> list[str]:
    evidence_raw = getattr(concern, "evidence", ())
    return [
        str(entry).strip()
        for entry in evidence_raw
        if isinstance(entry, str) and entry.strip()
    ][:4]


def _concern_source_issues(concern: Any) -> tuple[str, ...]:
    return tuple(
        str(sid)
        for sid in getattr(concern, "source_issues", ())
        if isinstance(sid, str) and sid
    )


def _detector_from_source_id(source_id: str) -> str:
    return source_id.split("::", 1)[0] if "::" in source_id else ""
