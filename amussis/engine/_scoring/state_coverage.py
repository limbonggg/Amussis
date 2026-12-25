"""Scan coverage projection helpers for state-integrated scoring."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from amussis.base.coercions import coerce_confidence, coerce_mapping
from amussis.base.rounding import rounded_confidence
from amussis.engine.contracts.coverage_types import ScanCoverageRecord
from amussis.engine.contracts.issues import is_scoring_excluded_detector
from amussis.engine.contracts.state_types import StateModel


def _active_scan_coverage(state: StateModel) -> ScanCoverageRecord:
    """Select the one language coverage record this score recompute is about.

    ``scan_coverage`` is a per-language map persisted by
    ``persist_scan_coverage`` under the language actually scanned; nothing
    ever writes ``state["lang"]``, so keying the lookup on it dropped every
    reduction in a multi-language project -- the recompute fell through to
    the empty record and republished ``full``/``1.0`` for the language just
    scanned. The keys that *are* written decide instead: the highest
    ``coverage_seq`` wins (``persist_scan_coverage`` stamps it before scoring
    runs, and it stays ordered even when two writes share one second), then
    the newest ``updated_at`` for legacy payloads, then the language on the
    latest history row, then the single entry of a one-language state.
    """
    scan_coverage = coerce_mapping(state.get("scan_coverage"))
    if not scan_coverage:
        return {}

    latest_name: str | None = None
    latest_key: tuple[int, int | str] | None = None
    for name, payload in scan_coverage.items():
        if not isinstance(payload, dict):
            continue
        sequence = payload.get("coverage_seq")
        if isinstance(sequence, int) and not isinstance(sequence, bool):
            key: tuple[int, int | str] = (1, sequence)
        else:
            stamp = payload.get("updated_at")
            if not isinstance(stamp, str) or not stamp:
                continue
            key = (0, stamp)
        if latest_key is None or key > latest_key:
            latest_name, latest_key = str(name), key
    if latest_name is not None:
        payload = scan_coverage[latest_name]
        return cast(ScanCoverageRecord, payload) if isinstance(payload, dict) else {}

    history = state.get("scan_history")
    if isinstance(history, list) and history:
        latest = history[-1]
        if isinstance(latest, dict):
            lang_name = latest.get("lang")
            if isinstance(lang_name, str) and lang_name:
                payload = scan_coverage.get(lang_name)
                if isinstance(payload, dict):
                    return cast(ScanCoverageRecord, payload)

    if len(scan_coverage) == 1:
        only = next(iter(scan_coverage.values()))
        return cast(ScanCoverageRecord, only) if isinstance(only, dict) else {}
    return {}


def _full_score_confidence_payload() -> dict[str, object]:
    """Return a score_confidence dict indicating full (unreduced) coverage."""
    return {
        "status": "full",
        "confidence": 1.0,
        "detectors": [],
        "dimensions": [],
    }


def _collect_reduced_detectors(
    detectors_payload: dict,
) -> dict[str, dict[str, object]]:
    """Filter detectors_payload to those with reduced status or sub-1.0 confidence."""
    reduced: dict[str, dict[str, object]] = {}
    for detector, raw in detectors_payload.items():
        if not isinstance(raw, dict):
            continue
        status = str(raw.get("status", "full")).lower()
        confidence = coerce_confidence(raw.get("confidence"), default=1.0)
        if status != "reduced" and confidence >= 1.0:
            continue
        if status == "reduced" and confidence >= 1.0:
            raw = {**raw, "confidence": 0.99}
        reduced[str(detector)] = dict(raw)
    return reduced


def _score_confidence_detector_entry(
    detector: str, payload: dict[str, object]
) -> dict[str, object]:
    """Build a single score_confidence detector entry from a reduced-detector payload."""
    return {
        "detector": detector,
        "status": str(payload.get("status", "reduced")),
        "confidence": _rounded_confidence(
            coerce_confidence(payload.get("confidence"), default=1.0),
            status=str(payload.get("status", "reduced")),
        ),
        "summary": str(payload.get("summary", "") or ""),
        "impact": str(payload.get("impact", "") or ""),
        "remediation": str(payload.get("remediation", "") or ""),
        "tool": str(payload.get("tool", "") or ""),
        "reason": str(payload.get("reason", "") or ""),
    }


def _reduced_coverage_detectors(state: StateModel) -> dict[str, dict[str, object]]:
    """The active scan's detectors whose coverage is not full confidence."""
    coverage_payload = _active_scan_coverage(state)
    return _collect_reduced_detectors(coerce_mapping(coverage_payload.get("detectors")))


def _configured_detector_weights(
    all_detectors: Mapping[str, Mapping[str, object]],
) -> dict[str, float]:
    """Configured weight of each participating detector in its dimension.

    Each detector's weight is its dimension's configured weight split across
    participating detectors; scoring-excluded zero-weight pseudo-detectors do
    not shrink that share, and the subjective pool is excluded.
    """
    from amussis.engine._scoring.policy.core import (
        DIMENSIONS,
        MECHANICAL_DIMENSION_WEIGHTS,
    )

    participating = {
        detector for detector, payload in all_detectors.items()
        if isinstance(payload, Mapping) and not is_scoring_excluded_detector(detector)
    }
    weights: dict[str, float] = {}
    for dimension in DIMENSIONS:
        members = [d for d in dimension.detectors if d in participating]
        if not members:
            continue
        base = MECHANICAL_DIMENSION_WEIGHTS.get(dimension.name.lower(), 1.0)
        share = base / len(members)
        weights.update(dict.fromkeys(members, share))
    return weights


def _active_scan_language(state: StateModel) -> str | None:
    """Return the language whose coverage record is active, when identifiable."""
    scan_coverage = coerce_mapping(state.get("scan_coverage"))
    active = _active_scan_coverage(state)
    for name, payload in scan_coverage.items():
        if payload is active:
            return str(name)
    lang = state.get("lang")
    if isinstance(lang, str) and lang in scan_coverage:
        return lang
    return None


def _active_scan_coverage_detectors(
    state: StateModel,
) -> dict[str, dict[str, object]]:
    """The active scan's coverage records keyed by detector id."""
    coverage_payload = _active_scan_coverage(state)
    detectors = coerce_mapping(coverage_payload.get("detectors"))
    return {
        str(detector): record
        for detector, record in detectors.items()
        if isinstance(record, dict)
    }


def _declared_detector_ids(state: StateModel, lang: str | None) -> set[str]:
    """Read declared detector ids for the active language, if available."""
    from amussis.engine.contracts.state_reads import scan_metadata_by_lang

    entries = scan_metadata_by_lang(state)
    if lang is not None:
        metadata = entries.get(lang, {})
    elif len(entries) == 1:
        metadata = next(iter(entries.values()))
    else:
        return set()
    raw = metadata.get("declared_detectors")
    if not isinstance(raw, (list, tuple, set, frozenset)):
        return set()
    return {item for item in raw if isinstance(item, str) and item}


def _potential_detector_ids(state: StateModel, lang: str | None) -> set[str]:
    """Read detector ids with persisted potential evidence for the active scan."""
    potentials = coerce_mapping(state.get("potentials"))
    if lang is not None:
        entries = potentials.get(lang)
    elif len(potentials) == 1:
        entries = next(iter(potentials.values()))
    else:
        return set()
    if not isinstance(entries, Mapping):
        return set()
    return {str(detector) for detector in entries}


def _dimension_detector_ids(
    dimension_scores: Mapping[str, object] | None,
) -> set[str]:
    """Read detector ids participating in freshly materialized dimensions."""
    if dimension_scores is None:
        return set()
    detected: set[str] = set()
    for data in dimension_scores.values():
        if not isinstance(data, dict):
            continue
        detectors = coerce_mapping(data.get("detectors"))
        detected.update(
            str(detector)
            for detector, metadata in detectors.items()
            if isinstance(metadata, dict)
            and str(detector) != "subjective_assessment"
        )
    return detected


def _confidence_coverage_detectors(
    state: StateModel,
    *,
    dimension_scores: Mapping[str, object] | None = None,
) -> dict[str, dict[str, object]]:
    """Combine ledger records with measured or declared detector membership.

    Most successful phases do not write a full coverage record. Their fresh
    dimension rows, declared ids, and potentials still establish configured
    weight, so synthesize full records only for this weighting input. The
    synthesized records are never persisted into ``scan_coverage``.
    """
    detectors = _active_scan_coverage_detectors(state)
    lang = _active_scan_language(state)
    measured_or_declared = _dimension_detector_ids(dimension_scores)
    measured_or_declared.update(_declared_detector_ids(state, lang))
    measured_or_declared.update(_potential_detector_ids(state, lang))
    for detector in sorted(measured_or_declared):
        detectors.setdefault(detector, {"status": "full", "confidence": 1.0})
    return detectors


def _has_configured_weight_basis(
    state: StateModel,
    dimension_scores: Mapping[str, object] | None,
) -> bool:
    """Whether fresh state supplies a canonical configured-weight context."""
    lang = _active_scan_language(state)
    if _declared_detector_ids(state, lang) or _potential_detector_ids(state, lang):
        return True
    if dimension_scores is None:
        return False
    from amussis.engine._scoring.policy.core import (
        DIMENSIONS_BY_NAME,
        MECHANICAL_DIMENSION_WEIGHTS,
    )

    for name in dimension_scores:
        normalized = " ".join(str(name).strip().lower().split())
        if str(name) in DIMENSIONS_BY_NAME or normalized in MECHANICAL_DIMENSION_WEIGHTS:
            return True
    return False


def _detector_weight(detector: str, weights: Mapping[str, float]) -> float:
    """Return a participating detector's weight, excluding zero-weight backlog ids."""
    if is_scoring_excluded_detector(detector):
        return 0.0
    return weights.get(detector, 1.0)


def _coverage_weight_totals(
    all_detectors: Mapping[str, Mapping[str, object]],
    reduced_detectors: Mapping[str, Mapping[str, object]],
    *,
    weights: Mapping[str, float],
) -> tuple[float, float]:
    """Return total participating weight and its reduced share."""
    total = 0.0
    reduced = 0.0
    for detector in sorted(all_detectors):
        if not isinstance(all_detectors[detector], Mapping):
            continue
        weight = _detector_weight(detector, weights)
        total += weight
        if detector in reduced_detectors:
            reduced += weight
    return total, reduced


def _confidence_from_weight_totals(
    total_weight: float,
    reduced_weight: float,
) -> float:
    """Convert configured weight totals to the documented confidence fallback."""
    if total_weight <= 0 or reduced_weight >= total_weight:
        return 0.0
    return 1.0 - reduced_weight / total_weight


def _aggregate_coverage_confidence(
    reduced_detectors: Mapping[str, Mapping[str, object]],
) -> float:
    """Compatibility min-confidence roll-up for scan-ledger callers.

    ``score_confidence`` uses the configured-weight calculation directly;
    this helper intentionally retains the ledger's conservative worst-
    detector semantics for any legacy importer.
    """
    reduced = [
        payload
        for payload in reduced_detectors.values()
        if isinstance(payload, Mapping) and payload.get("status") == "reduced"
    ]
    if not reduced:
        return 1.0
    return min(
        coerce_confidence(payload.get("confidence"), default=1.0)
        for payload in reduced
    )


def scan_coverage_rollup(
    detectors: Mapping[str, Mapping[str, object]],
) -> tuple[str, float]:
    """Compatibility export for the original scan-ledger roll-up."""
    reduced = {
        str(detector): payload
        for detector, payload in detectors.items()
        if isinstance(payload, Mapping) and payload.get("status") == "reduced"
    }
    if not reduced:
        return "full", 1.0
    confidence = _aggregate_coverage_confidence(reduced)
    return "reduced", _rounded_confidence(confidence, status="reduced")


def _rounded_confidence(value: float, *, status: str = "full") -> float:
    """Keep the existing precision without rounding a reduced share to 0 or 1."""
    return rounded_confidence(value, status=status)


def _score_confidence_payload(
    reduced_detectors: Mapping[str, Mapping[str, object]],
    reduced_dimensions: list[str],
    *,
    all_detectors: Mapping[str, Mapping[str, object]] | None = None,
    weighted: bool = True,
) -> dict[str, object]:
    """Project reduced detector coverage into the persisted confidence record."""
    if not reduced_detectors:
        return _full_score_confidence_payload()
    if not weighted:
        # Sparse legacy/non-canonical dimension payloads have no configured
        # weight context. Keep the previous detector-minimum as the documented
        # unknown fallback instead of inventing a weighted share.
        entries = [
            _score_confidence_detector_entry(det, dict(payload))
            for det, payload in reduced_detectors.items()
        ]
        confidence = min(
            coerce_confidence(payload.get("confidence"), default=1.0)
            for payload in reduced_detectors.values()
        )
        return {
            "status": "reduced",
            "confidence": _rounded_confidence(confidence, status="reduced"),
            "detectors": entries,
            "dimensions": sorted(set(reduced_dimensions)),
        }
    if all_detectors is None:
        all_detectors = reduced_detectors
    weights = _configured_detector_weights(all_detectors)
    total_weight, reduced_weight = _coverage_weight_totals(
        all_detectors, reduced_detectors, weights=weights
    )
    if reduced_weight <= 0:
        return _full_score_confidence_payload()
    confidence = _confidence_from_weight_totals(total_weight, reduced_weight)
    score_confidence_detectors = []
    for det, payload in reduced_detectors.items():
        entry = _score_confidence_detector_entry(det, dict(payload))
        weight = _detector_weight(det, weights)
        entry["weight"] = weight
        entry["weight_share"] = weight / total_weight if total_weight > 0 else 0.0
        score_confidence_detectors.append(entry)
    return {
        "status": "reduced",
        "confidence": _rounded_confidence(confidence, status="reduced"),
        "detectors": score_confidence_detectors,
        "dimensions": sorted(set(reduced_dimensions)),
    }


def publish_scan_coverage_confidence(state: StateModel) -> None:
    """Write ``score_confidence`` from active coverage, dimension-free.

    The confidence record is a whole-document statement about how much of the
    measurement was actually available; a scan that measured nothing still
    ran under whatever coverage it had. Callers that materialize dimensions
    annotate them in the same pass; the nothing-measured branch has no fresh
    dimensions, so it publishes the detector entries alone.
    """
    all_detectors = _confidence_coverage_detectors(state)
    reduced_detectors = _reduced_coverage_detectors(state)
    mutable = cast(dict[str, Any], state)
    mutable["score_confidence"] = _score_confidence_payload(
        reduced_detectors, [], all_detectors=all_detectors
    )


def apply_scan_coverage_to_dimension_scores(
    state: StateModel,
    *,
    dimension_scores: Mapping[str, object],
) -> None:
    weighted = _has_configured_weight_basis(state, dimension_scores)
    all_detectors = _confidence_coverage_detectors(
        state, dimension_scores=dimension_scores
    )
    reduced_detectors = _reduced_coverage_detectors(state)

    reduced_dimensions: list[str] = []
    for dim_name, dim_data in dimension_scores.items():
        if not isinstance(dim_data, dict):
            continue
        detectors = coerce_mapping(dim_data.get("detectors"))

        impacts: list[dict[str, object]] = []
        for detector_name, detector_meta in detectors.items():
            reduced = reduced_detectors.get(str(detector_name))
            if not isinstance(detector_meta, dict):
                continue
            if reduced is None:
                detector_meta.pop("coverage_status", None)
                detector_meta.pop("coverage_confidence", None)
                detector_meta.pop("coverage_summary", None)
                continue
            status = str(reduced.get("status", "reduced"))
            confidence = _rounded_confidence(
                coerce_confidence(reduced.get("confidence"), default=1.0),
                status=status,
            )
            summary = str(reduced.get("summary", "") or "")
            detector_meta["coverage_status"] = status
            detector_meta["coverage_confidence"] = confidence
            detector_meta["coverage_summary"] = summary
            impacts.append(
                {
                    "detector": str(detector_name),
                    "status": status,
                    "confidence": confidence,
                    "summary": summary,
                }
            )

        if not impacts:
            dim_data.pop("coverage_status", None)
            dim_data.pop("coverage_confidence", None)
            dim_data.pop("coverage_impacts", None)
            continue

        reduced_dimensions.append(str(dim_name))
        dim_data["coverage_status"] = "reduced"
        dim_data["coverage_confidence"] = _rounded_confidence(
            min(
                coerce_confidence(item.get("confidence"), default=1.0)
                for item in impacts
            ),
            status="reduced",
        )
        dim_data["coverage_impacts"] = impacts

    mutable = cast(dict[str, Any], state)
    mutable["score_confidence"] = _score_confidence_payload(
        reduced_detectors,
        reduced_dimensions,
        all_detectors=all_detectors,
        weighted=weighted,
    )


__all__ = [
    "apply_scan_coverage_to_dimension_scores",
    "publish_scan_coverage_confidence",
    "scan_coverage_rollup",
]
