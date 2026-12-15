"""Public port for persisted detector-potential records.

State merges own scope and eligibility; the scoring provider owns the
measurement unit. This port exposes the potential record write plus the
incomplete-evidence reads the snapshot door needs, shared across those
private package boundaries without making state import scoring internals.
"""

from __future__ import annotations

from amussis.engine._scoring.potential_records import (
    incomplete_only_detector_scopes,
    incomplete_scope_qualification,
    only_incomplete_potentials,
    updated_potential_record,
)

__all__ = [
    "incomplete_only_detector_scopes",
    "incomplete_scope_qualification",
    "only_incomplete_potentials",
    "updated_potential_record",
]
