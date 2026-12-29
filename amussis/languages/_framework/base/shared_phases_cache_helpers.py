"""Pure decoding helpers for shared-phase detector cache payloads."""

from __future__ import annotations

from typing import Literal

from amussis.languages._framework.base.shared_phases_cache_validation import (
    _valid_cached_security_entry,
)
from amussis.languages._framework.base.types import DetectorCoverageStatus


def _coverage_status(value: object) -> Literal["full", "reduced"] | None:
    status = str(value).strip()
    if status == "full":
        return "full"
    if status == "reduced":
        return "reduced"
    return None


def _coverage_text(value: object) -> str:
    return str(value) if value else ""


def _decode_coverage_record(payload: object) -> DetectorCoverageStatus | None:
    """Rebuild coverage dataclass from serialized cache payload."""
    if not isinstance(payload, dict):
        return None
    detector = str(payload.get("detector", "")).strip()
    if not detector:
        return None
    status_value = _coverage_status(payload.get("status", ""))
    if status_value is None:
        return None
    confidence_raw = payload.get("confidence", 1.0)
    try:
        confidence = float(confidence_raw)
    except (TypeError, ValueError):
        confidence = 1.0
    return DetectorCoverageStatus(
        detector=detector,
        status=status_value,
        confidence=confidence,
        summary=_coverage_text(payload.get("summary", "")),
        impact=_coverage_text(payload.get("impact", "")),
        remediation=_coverage_text(payload.get("remediation", "")),
        tool=_coverage_text(payload.get("tool", "")),
        reason=_coverage_text(payload.get("reason", "")),
    )


def _cache_header_matches(
    cache: dict[str, object], *, version: int, fingerprint: str
) -> bool:
    return (
        cache.get("version") == version
        and cache.get("fingerprint") == fingerprint
    )


def _valid_cache_scanned_count(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _cached_security_coverage(
    cache: dict[str, object],
) -> tuple[DetectorCoverageStatus | None, bool]:
    raw_coverage = cache.get("coverage")
    if raw_coverage is None:
        return None, True
    coverage = _decode_coverage_record(raw_coverage)
    if coverage is None or coverage.status != "full":
        return None, False
    return coverage, True


def _all_security_entries_valid(entries: list[object]) -> bool:
    return all(_valid_cached_security_entry(entry) for entry in entries)


__all__ = [
    "_all_security_entries_valid",
    "_cache_header_matches",
    "_cached_security_coverage",
    "_decode_coverage_record",
    "_valid_cache_scanned_count",
]
