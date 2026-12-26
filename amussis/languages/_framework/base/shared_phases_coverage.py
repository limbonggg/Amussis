"""Canonical normalization helpers for detector coverage payloads.

The runtime recorder and the persisted projection both normalize through
``normalize_coverage_record``; its payload extraction, text/status coercion
and canonical record assembly live here so those rules stay in one cohesive
module while ``shared_phases_helpers`` stays under its size cap.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from amussis.base.coercions import coerce_confidence
from amussis.languages._framework.base.types_shared import (
    CoverageStatus,
    DetectorCoverageRecord,
)


def _coverage_payload_dict(raw: object) -> dict[str, Any] | None:
    """Return a plain mapping for a typed or legacy coverage payload.

    Typed dataclass payloads take priority over generic mappings so their
    declared fields are read consistently; unsupported values read as
    ``None``.
    """
    if raw is None:
        return None
    if hasattr(raw, "__dataclass_fields__"):
        return {
            key: getattr(raw, key)
            for key in getattr(raw, "__dataclass_fields__", {})
            if hasattr(raw, key)
        }
    if isinstance(raw, Mapping):
        return dict(raw)
    return None


def _coverage_text_field(
    payload: Mapping[str, Any],
    key: str,
    default: str = "",
) -> str:
    """Return one stripped text field, falling back when the value is falsy."""
    return str(payload.get(key) or default).strip()


def _normalize_coverage_status(
    payload: Mapping[str, Any],
) -> tuple[CoverageStatus, float]:
    """Return canonical status and confidence for one coverage payload.

    Status is compared case- and whitespace-insensitively with a ``full``
    fallback; a ``full`` record whose confidence is below 1.0 is downgraded
    to ``reduced``, and a reduced record clamps a full 1.0 down to 0.99.
    """
    raw_status = _coverage_text_field(payload, "status", "full").lower() or "full"
    confidence = coerce_confidence(payload.get("confidence"))
    normalized_status: CoverageStatus = (
        "reduced" if raw_status == "reduced" or confidence < 1.0 else "full"
    )
    if normalized_status == "reduced" and confidence >= 1.0:
        confidence = 0.99
    return normalized_status, confidence


def _coverage_record_fields(
    payload: Mapping[str, Any],
    detector: str,
    status: CoverageStatus,
    confidence: float,
) -> DetectorCoverageRecord:
    """Build the canonical record shape in its fixed key order."""
    return {
        "detector": detector,
        "status": status,
        "confidence": confidence,
        "summary": _coverage_text_field(payload, "summary"),
        "impact": _coverage_text_field(payload, "impact"),
        "remediation": _coverage_text_field(payload, "remediation"),
        "tool": _coverage_text_field(payload, "tool"),
        "reason": _coverage_text_field(payload, "reason"),
    }
