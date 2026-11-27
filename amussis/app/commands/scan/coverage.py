"""Coverage-confidence helpers used by scan workflow."""

from __future__ import annotations

from amussis import state as state_mod
from amussis.languages.framework import DetectorCoverageRecord, LangRun


def coerce_int(value: object, *, default: int) -> int:
    """Best-effort int coercion for config values."""
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if text:
            try:
                return int(text)
            except ValueError:
                return default
    return default


def coerce_float(value: object, *, default: float) -> float:
    """Best-effort float coercion for scan metadata payloads."""
    if isinstance(value, bool):
        return default
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        text = value.strip()
        if text:
            try:
                return float(text)
            except ValueError:
                return default
    return default


def _coerce_text(value: object) -> str:
    return str(value or "").strip()


def _coverage_payload_dict(raw: object) -> dict | None:
    if raw is None:
        return None
    if hasattr(raw, "__dataclass_fields__"):
        return {
            key: getattr(raw, key)
            for key in getattr(raw, "__dataclass_fields__", {})
            if hasattr(raw, key)
        }
    if isinstance(raw, dict):
        return dict(raw)
    return None


def normalize_coverage_warning(raw: object) -> DetectorCoverageRecord | None:
    """Normalize runtime coverage payloads to a stable typed shape."""
    payload = _coverage_payload_dict(raw)
    if payload is None:
        return None

    detector = _coerce_text(payload.get("detector"))
    if not detector:
        return None

    status = _coerce_text(payload.get("status", "full")).lower() or "full"
    confidence = coerce_float(payload.get("confidence"), default=1.0)
    summary = _coerce_text(payload.get("summary"))
    impact = _coerce_text(payload.get("impact"))
    remediation = _coerce_text(payload.get("remediation"))
    tool = _coerce_text(payload.get("tool"))
    reason = _coerce_text(payload.get("reason"))

    return {
        "detector": detector,
        "status": "reduced" if status == "reduced" or confidence < 1.0 else "full",
        "confidence": max(0.0, min(1.0, confidence)),
        "summary": summary,
        "impact": impact,
        "remediation": remediation,
        "tool": tool,
        "reason": reason,
    }


def reduced_detector_ids(lang: LangRun | None) -> frozenset[str]:
    """Detector ids whose normalized coverage record is reduced.

    ``lang.detector_coverage`` is keyed by the registered detector id the merge
    and the persisted ``scan_coverage.detectors`` record use. Status is taken
    from the normalizer, which downgrades a ``full`` record whose confidence is
    below 1.0, so the merge guard and the persisted coverage payload agree.
    Records the normalizer rejects are skipped, exactly as
    :func:`persist_scan_coverage` skips them.

    Partial runtime fakes that predate detector coverage carry no
    ``detector_coverage`` attribute; they read as fully covered, not as a crash.
    """
    if lang is None:
        return frozenset()

    coverage = getattr(lang, "detector_coverage", None)
    if not isinstance(coverage, dict):
        return frozenset()

    reduced: set[str] = set()
    for detector, payload in coverage.items():
        normalized = normalize_coverage_warning(payload)
        if normalized is None or normalized.get("status") != "reduced":
            continue
        detector_id = _coerce_text(detector) or _coerce_text(
            normalized.get("detector")
        )
        if detector_id:
            reduced.add(detector_id)
    return frozenset(reduced)


def seed_runtime_coverage_warnings(lang: LangRun | None) -> list[DetectorCoverageRecord]:
    """Collect preflight scan-coverage warnings and seed runtime coverage state."""
    if lang is None:
        return []

    warnings: list[DetectorCoverageRecord] = []
    raw_entries = lang.scan_coverage_prerequisites()
    for raw in raw_entries:
        normalized = normalize_coverage_warning(raw)
        if normalized is None:
            continue
        detector = str(normalized.get("detector", "")).strip()
        if detector:
            lang.detector_coverage[detector] = dict(normalized)
        if normalized.get("status") == "reduced":
            warnings.append(dict(normalized))
    lang.coverage_warnings = warnings
    return warnings


def persist_scan_coverage(
    state: state_mod.StateModel,
    lang: LangRun | None,
) -> None:
    """Persist detector coverage confidence for the active language scan."""
    if lang is None:
        return

    detectors: dict[str, DetectorCoverageRecord] = {}
    for detector, payload in lang.detector_coverage.items():
        normalized = normalize_coverage_warning(payload)
        if normalized is None:
            continue
        detectors[str(detector)] = normalized

    warnings: list[DetectorCoverageRecord] = []
    for warning in lang.coverage_warnings:
        normalized_warning = normalize_coverage_warning(warning)
        if normalized_warning is not None and normalized_warning.get("status") == "reduced":
            warnings.append(normalized_warning)

    reduced_entries = [
        payload
        for payload in detectors.values()
        if payload.get("status") == "reduced"
    ]
    if reduced_entries:
        confidence = min(
            coerce_float(entry.get("confidence"), default=1.0)
            for entry in reduced_entries
        )
        status = "reduced"
    else:
        confidence = 1.0
        status = "full"

    state.setdefault("scan_coverage", {})[lang.name] = {
        "status": status,
        "confidence": round(max(0.0, min(1.0, confidence)), 2),
        "detectors": detectors,
        "warnings": warnings,
        "external_test_file_count": coerce_int(
            getattr(lang, "external_test_file_count", 0), default=0
        ),
        "updated_at": state_mod.utc_now(),
    }


__all__ = [
    "coerce_float",
    "coerce_int",
    "normalize_coverage_warning",
    "persist_scan_coverage",
    "reduced_detector_ids",
    "seed_runtime_coverage_warnings",
]
