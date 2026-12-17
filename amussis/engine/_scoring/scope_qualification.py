"""Whole-document partial-scope qualification helpers.

Kept outside ``state_api`` so the scoring certification module can derive
partial-scope blockers from a recomputed working copy without creating a
facade cycle. ``state_api`` re-exports these names unchanged.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from amussis.base.coercions import coerce_mapping, coerce_number

from .policy.core import detector_policy
from .potential_records import incomplete_scope_qualification


def _is_incomplete_record(value: object) -> bool:
    """Whether *value* is a readable two-slot potential that is not complete."""
    return (
        isinstance(value, Mapping)
        and "value" in value
        and value.get("complete") is not True
        and coerce_number(value.get("value")) is not None
    )


def _incomplete_record_dimensions(potentials: Mapping[str, object]) -> set[str]:
    """Dimensions named by incomplete potential records, nested or flat."""
    dims: set[str] = set()
    for key, value in coerce_mapping(potentials).items():
        entries = (
            value.items()
            if isinstance(value, Mapping) and "value" not in value
            else [(key, value)]
        )
        for detector, index in entries:
            if not _is_incomplete_record(index):
                continue
            dimension = detector_policy(str(detector)).dimension
            if dimension:
                dims.add(dimension)
    return dims


def partial_scope_dimensions(state: Mapping[str, Any]) -> set[str]:
    """Dimensions whose basis includes incomplete potential records."""
    dims = {
        str(name)
        for name, data in coerce_mapping(state.get("dimension_scores")).items()
        if isinstance(data, dict) and data.get("partial_scope")
    }
    dims |= _incomplete_record_dimensions(coerce_mapping(state.get("potentials")))
    return dims


def partial_scope_qualification(state: Mapping[str, Any]) -> str | None:
    """Mixed-state scope note: dimensions fed by incomplete potentials."""
    dims = partial_scope_dimensions(state)
    if not dims:
        return None
    return ", ".join(sorted(dims)) + " measured on incomplete potentials"


def whole_document_scope_qualification(state: Mapping[str, Any]) -> str | None:
    """Whole-document scope note: incomplete-only or mixed partial scope."""
    return incomplete_scope_qualification(
        coerce_mapping(state.get("potentials"))
    ) or partial_scope_qualification(state)


__all__ = [
    "_incomplete_record_dimensions",
    "_is_incomplete_record",
    "partial_scope_dimensions",
    "partial_scope_qualification",
    "whole_document_scope_qualification",
]
