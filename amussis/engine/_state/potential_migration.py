"""Schema v5 -> v6 potential migration: legacy ints become records."""

from __future__ import annotations

from typing import Any

from amussis.base.coercions import coerce_number


def _wrap_legacy_potential(value: object) -> object:
    """Wrap one legacy integer index as an incomplete v6 headline record.

    Existing two-slot records pass through untouched; unreadable indexes
    are left as stored (the scoring readers skip them). The wrap lives
    here, beside the ladder, rather than in the scoring records module:
    migration is a persistence-shape step, and ``_state`` reading its own
    historical shapes keeps the layering one-directional.
    """
    if isinstance(value, dict) and "value" in value:
        return value
    number = coerce_number(value)
    if number is None or number < 0:
        return value
    return {
        "value": int(number),
        "unit": "unknown",
        "scope": "unknown",
        "scan": None,
        "complete": False,
        "scoped": None,
    }


def migrate_v5_to_v6(state: dict[str, Any]) -> None:
    """Wrap legacy integer potentials as incomplete v6 headline records.

    A wrapped integer keeps its value for sample computations but is not
    eligible evidence: provenance (unit/scope/scan) is unknown and
    ``complete`` stays ``False`` until a full confirmed scan re-measures
    the detector.
    """
    potentials = state.get("potentials")
    if not isinstance(potentials, dict):
        return
    for key, value in list(potentials.items()):
        if isinstance(value, dict) and "value" not in value:
            potentials[key] = {
                detector: _wrap_legacy_potential(index)
                for detector, index in value.items()
            }
        else:
            potentials[key] = _wrap_legacy_potential(value)


__all__ = ["migrate_v5_to_v6"]
