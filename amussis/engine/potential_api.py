"""Public writer for persisted detector-potential provenance.

State merges own scope and eligibility; the scoring provider owns the
measurement unit. This port exposes the single operation shared across those
private package boundaries without making state import scoring internals.
"""

from __future__ import annotations

from amussis.engine._scoring.potential_records import updated_potential_record

__all__ = ["updated_potential_record"]
