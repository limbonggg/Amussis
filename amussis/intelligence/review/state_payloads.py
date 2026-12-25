"""Typed state payload helpers for review command flows."""

from __future__ import annotations

from amussis.engine.contracts.state_types import AssessmentImportAuditEntry


def append_assessment_import_audit(
    state: dict,
    entry: AssessmentImportAuditEntry,
) -> None:
    """Append typed assessment import audit entry into state."""
    audit = state.get("assessment_import_audit")
    if not isinstance(audit, list):
        audit = []
        state["assessment_import_audit"] = audit
    audit.append(entry)


__all__ = [
    "AssessmentImportAuditEntry",
    "append_assessment_import_audit",
]
