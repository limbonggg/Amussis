"""Shared security-entry factory for TypeScript security detectors."""

from __future__ import annotations

from amussis.engine.detectors.security import rules as security_detector_mod


def _make_security_entry(
    filepath: str,
    line_num: int,
    line: str,
    *,
    check_id: str,
    summary: str,
    severity: str,
    confidence: str,
    remediation: str,
    occurrence: str | None = None,
) -> dict[str, object]:
    """Build one security entry.

    ``occurrence`` disambiguates repeated matches of the same ``check_id`` on
    one source line; the issue ID is otherwise ``security::<check>::<path>::
    <line>`` and a second same-line finding would overwrite the first.
    Callers must leave it ``None`` for a single match so saved suppressions
    keyed by the plain ID keep working.
    """
    return security_detector_mod.make_security_entry(
        filepath,
        line_num,
        line,
        security_detector_mod.SecurityRule(
            check_id=check_id,
            summary=summary,
            severity=severity,
            confidence=confidence,
            remediation=remediation,
        ),
        occurrence=occurrence,
    )


__all__ = ["_make_security_entry"]
