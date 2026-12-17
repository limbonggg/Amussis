"""Blockers and evidence extraction helpers for the certification gate."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, cast

from amussis.base.coercions import (
    coerce_confidence,
    coerce_mapping,
    coerce_number,
    coerce_percent,
    coerce_sequence,
)
from amussis.engine.contracts.state_reads import (
    scan_metrics_available,
    scan_metadata_by_lang,
    scan_source,
)

from .potential_records import only_incomplete_potentials

CERTIFICATION_BLOCKER_ORDER: tuple[str, ...] = (
    "no_scan",
    "scan_metrics_unavailable",
    "recompute_failed",
    "no_measured_evidence",
    "score_unavailable",
    "coverage_unknown",
    "coverage_incomplete",
    "incomplete_detector_evidence",
    "coverage_reduced",
    "score_confidence_reduced",
    "scoring_degraded",
    "partial_scope",
    "subjective_review_missing",
    "subjective_review_unverified",
    "subjective_review_provisional",
    "subjective_review_stale",
    "queue_not_drained",
    "target_not_met",
)
_SUBJECTIVE_CODES = frozenset(
    {
        "subjective_review_missing",
        "subjective_review_unverified",
        "subjective_review_provisional",
        "subjective_review_stale",
    }
)
_UNAVAILABLE_CODES = frozenset(
    {
        "no_scan",
        "scan_metrics_unavailable",
        "recompute_failed",
        "no_measured_evidence",
        "score_unavailable",
    }
)
_BLOCKER_REMEDIES: dict[str, str] = {
    "no_scan": "Run `amussis scan` to record a scan.",
    "scan_metrics_unavailable": "Run `amussis scan`; a reconstructed plan cannot certify scan metrics.",
    "recompute_failed": "Repair the state document or rerun `amussis scan`; stored scores are not trusted.",
    "no_measured_evidence": "Run a complete `amussis scan` to record measured detector evidence.",
    "score_unavailable": "Run a complete `amussis scan` to measure the strict score.",
    "coverage_unknown": "Re-run `amussis scan` so declared detector coverage is recorded.",
    "coverage_incomplete": "Run `amussis scan` with every declared detector available.",
    "incomplete_detector_evidence": "Run a project-wide `amussis scan` to replace incomplete detector evidence.",
    "coverage_reduced": "Restore the missing tooling and re-run `amussis scan` for full coverage.",
    "score_confidence_reduced": "Resolve the reduced-confidence causes and re-run `amussis scan`.",
    "scoring_degraded": "Re-run `amussis scan` after restoring the missing scoring denominators.",
    "partial_scope": "Run a project-wide `amussis scan` (no narrowed scope) to certify the score.",
    "subjective_review_missing": "Run `amussis review --prepare` and import verified review assessments.",
    "subjective_review_unverified": "Import review evidence with `attested_external` or `trusted_internal` provenance; operator attestation does not certify.",
    "subjective_review_provisional": "Replace provisional manual-override assessments with verified review evidence.",
    "subjective_review_stale": "Refresh stale subjective assessments and re-import them with verified provenance.",
    "queue_not_drained": "Run `amussis next` to drain the open work queue before certifying.",
    "target_not_met": "Run `amussis next` to close the strict-score gap.",
}
_SCORE_KEYS = (
    ("overall", "overall_score"),
    ("objective", "objective_score"),
    ("strict", "strict_score"),
    ("verified", "verified_strict_score"),
)


def certification_blocker_remedy(code: str) -> str:
    """Stable remedy hint for one certification blocker code."""
    return _BLOCKER_REMEDIES.get(
        code, "Run `amussis check` after updating scan evidence."
    )


def make_blocker(
    code: str,
    message: str,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "code": code,
        "category": "subjective"
        if code in _SUBJECTIVE_CODES
        else ("target" if code == "target_not_met" else "mechanical"),
        "message": message,
        "details": details or {},
    }


def ordered_blockers(
    by_code: Mapping[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    return [
        by_code[code]
        for code in CERTIFICATION_BLOCKER_ORDER
        if code in by_code
    ]


def unavailable_scores() -> dict[str, float | None]:
    """The score mapping that claims nothing: every aggregate is unknown."""
    return {name: None for name, _ in _SCORE_KEYS}


def measured_snapshot_scores(
    state: Mapping[str, Any],
) -> dict[str, float | None]:
    if not scan_metrics_available(state):
        return unavailable_scores()
    potentials = coerce_mapping(state.get("potentials"))
    if only_incomplete_potentials(potentials):
        return unavailable_scores()
    return {
        name: coerce_percent(state.get(source_key))
        for name, source_key in _SCORE_KEYS
    }


def undeclared_measured_languages(evidence: Mapping[str, Any]) -> list[str]:
    """Languages that measured detectors without recording a declared set.

    The global coverage ratio is computed from declared sets only, so a
    language with no declaration is skipped rather than counted as unknown:
    a project whose other languages are fully measured still reports 100%.
    """
    undeclared: list[str] = []
    for lang, raw_entry in coerce_mapping(evidence.get("by_language")).items():
        entry = coerce_mapping(raw_entry)
        measured = [
            str(det)
            for det in coerce_sequence(entry.get("measured_detectors"))
            if isinstance(det, str) and det
        ]
        if measured and not entry.get("declared_detectors"):
            undeclared.append(str(lang))
    return sorted(undeclared)


def fallback_scores(state: Mapping[str, Any]) -> dict[str, float | None]:
    """Display-only fallback scores when no complete measured evidence exists."""
    if scan_source(state) == "empty":
        return {
            name: coerce_percent(state.get(source_key))
            for name, source_key in _SCORE_KEYS
        }
    return measured_snapshot_scores(state)


def declared_detectors(state: Mapping[str, Any]) -> dict[str, Any]:
    declared: dict[str, Any] = {}
    for lang, entry in scan_metadata_by_lang(state).items():
        if isinstance(entry, Mapping):
            declared[str(lang)] = entry.get("declared_detectors")
    return declared


def coverage_reduced_entries(scan_coverage: object) -> dict[str, list[str]]:
    coverage = coerce_mapping(scan_coverage)
    reduced: dict[str, list[str]] = {}
    for lang_name, raw_entry in sorted(coverage.items()):
        entry = coerce_mapping(raw_entry)
        detectors = coerce_mapping(entry.get("detectors"))
        reduced_ids: list[str] = []
        for detector_id, record in sorted(detectors.items()):
            record_map = coerce_mapping(record)
            status = str(record_map.get("status") or "full").strip().lower()
            confidence = coerce_confidence(
                record_map.get("confidence"), default=1.0
            )
            if (
                status == "reduced" or confidence < 1.0
            ) and str(detector_id) not in reduced_ids:
                reduced_ids.append(str(detector_id))
        entry_status = str(entry.get("status") or "full").strip().lower()
        entry_confidence = coerce_confidence(entry.get("confidence"), default=1.0)
        if reduced_ids or entry_status == "reduced" or entry_confidence < 1.0:
            reduced[str(lang_name)] = sorted(reduced_ids)
    return reduced


def score_confidence_details(state: Mapping[str, Any]) -> dict[str, Any] | None:
    raw = state.get("score_confidence")
    if not isinstance(raw, Mapping):
        return None
    confidence = coerce_confidence(raw.get("confidence"), default=1.0)
    status = str(raw.get("status") or "").strip().lower()
    reduced_detectors: set[str] = set()
    for item in coerce_sequence(raw.get("detectors")):
        entry = coerce_mapping(item)
        entry_status = str(entry.get("status") or "full").strip().lower()
        entry_confidence = coerce_confidence(
            entry.get("confidence"), default=1.0
        )
        if entry_status == "reduced" or entry_confidence < 1.0:
            detector = str(
                entry.get("detector") or entry.get("name") or "unknown"
            ).strip()
            reduced_detectors.add(detector or "unknown")
    dimensions = sorted(
        {
            str(dim)
            for dim in coerce_sequence(raw.get("dimensions"))
            if isinstance(dim, str) and dim
        }
    )
    if not (
        status == "reduced"
        or confidence < 1.0
        or reduced_detectors
        or dimensions
    ):
        return None
    return {
        "status": status or "full",
        "confidence": confidence,
        "detectors": sorted(reduced_detectors),
        "dimensions": dimensions,
    }


def coverage_incomplete_details(
    evidence: Mapping[str, Any],
) -> dict[str, Any]:
    by_lang = coerce_mapping(evidence.get("by_language"))
    missing_by_lang: dict[str, list[str]] = {}
    all_missing: set[str] = set()
    for lang, raw_entry in sorted(by_lang.items()):
        entry = coerce_mapping(raw_entry)
        declared = entry.get("declared_detectors")
        if not isinstance(declared, Sequence) or isinstance(declared, str):
            continue
        measured = {
            str(det)
            for det in coerce_sequence(entry.get("measured_detectors"))
            if isinstance(det, str)
        }
        missing = sorted(
            {
                str(det)
                for det in declared
                if isinstance(det, str) and str(det) not in measured
            }
        )
        if missing:
            missing_by_lang[str(lang)] = missing
            all_missing.update(missing)
    return {
        "coverage": coerce_number(evidence.get("coverage"), default=0.0),
        "missing_detectors": sorted(all_missing),
        "languages": sorted(missing_by_lang),
        "missing_by_language": missing_by_lang,
    }


def find_audit_entry(
    payload: Mapping[str, Any],
    dim: str,
    audit_entries: Sequence[Mapping[str, Any]],
) -> Mapping[str, Any] | None:
    assessed_at = payload.get("assessed_at")
    assessed_text = assessed_at.strip() if isinstance(assessed_at, str) else ""
    import_id = payload.get("assessment_import_id")
    # The revision timestamp identifies the latest import that wrote *dim*;
    # it wins over a stale payload import id (e.g. manual override after a
    # trusted import without updating assessment_import_id).
    if assessed_text:
        for entry in reversed(audit_entries):
            timestamps = entry.get("assessment_timestamps")
            if isinstance(timestamps, Mapping) and timestamps.get(dim) == assessed_text:
                return entry
    if isinstance(import_id, str) and import_id:
        for entry in reversed(audit_entries):
            if entry.get("assessment_import_id") != import_id:
                continue
            timestamps = entry.get("assessment_timestamps")
            if (
                isinstance(timestamps, Mapping)
                and dim in timestamps
                and assessed_text
                and str(timestamps.get(dim) or "").strip() != assessed_text
            ):
                continue
            return entry
        return None
    for entry in reversed(audit_entries):
        if entry.get("assessment_import_id"):
            continue
        timestamps = entry.get("assessment_timestamps")
        if isinstance(timestamps, Mapping):
            if dim not in timestamps:
                continue
            if assessed_text and str(timestamps.get(dim) or "").strip() != assessed_text:
                continue
            return entry
        # Legacy audit rows carry only the import-level mode/timestamp.
        return entry
    provenance = payload.get("provenance")
    if isinstance(provenance, Mapping):
        mode = provenance.get("mode")
        if isinstance(mode, str) and mode:
            return {"mode": mode}
    elif isinstance(provenance, str) and provenance:
        return {"mode": provenance}
    for key in ("provenance_mode", "assessment_mode", "mode"):
        mode = payload.get(key)
        if isinstance(mode, str) and mode:
            return {"mode": mode}
    return None


__all__ = [
    "CERTIFICATION_BLOCKER_ORDER",
    "_SUBJECTIVE_CODES",
    "_UNAVAILABLE_CODES",
    "certification_blocker_remedy",
    "coverage_incomplete_details",
    "coverage_reduced_entries",
    "declared_detectors",
    "fallback_scores",
    "find_audit_entry",
    "make_blocker",
    "measured_snapshot_scores",
    "ordered_blockers",
    "score_confidence_details",
]
