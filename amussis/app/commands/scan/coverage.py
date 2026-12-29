"""Coverage-confidence helpers used by scan workflow."""

from __future__ import annotations

from typing import Any

from amussis import state as state_mod
from amussis.base.rounding import rounded_confidence
from amussis.engine.detectors.test_coverage.io import CoverageReadLoss
from amussis.languages.framework import (
    PHASE_FAILURE_REASON,
    DetectorCoverageRecord,
    DetectorCoverageStatus,
    LangRun,
    normalize_coverage_record,
    record_detector_coverage,
    treesitter_extras_coverage_records,
)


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


def normalize_coverage_warning(raw: object) -> DetectorCoverageRecord | None:
    """Normalize runtime coverage payloads to a stable typed shape.

    The canonical implementation lives with the recorder, so the runtime write
    and the persisted projection cannot drift apart about what ``reduced``
    means.
    """
    return normalize_coverage_record(raw)


def _clean_phase_detector_id(raw: object) -> str:
    if not isinstance(raw, str):
        return ""
    return raw.strip()


def _phase_declared_ids(phase: object) -> tuple[str, ...]:
    raw_ids = getattr(phase, "detector_ids", ()) or ()
    if isinstance(raw_ids, str):
        raw_ids = (raw_ids,)
    try:
        iterator = iter(raw_ids)
    except TypeError:
        return ()
    ids: list[str] = []
    for raw in iterator:
        detector_id = _clean_phase_detector_id(raw)
        if detector_id:
            ids.append(detector_id)
    return tuple(ids)


def _coverage_detector_id(detector: object, payload: object) -> str:
    fallback = payload.get("detector") if isinstance(payload, dict) else None
    return _coerce_text(detector) or _coerce_text(fallback)


def _reduced_normalized(payload: object) -> DetectorCoverageRecord | None:
    normalized = normalize_coverage_warning(payload)
    if normalized is None:
        return None
    if normalized.get("status") != "reduced":
        return None
    return normalized


def _is_phase_failure(payload: object) -> bool:
    normalized = _reduced_normalized(payload)
    if normalized is None:
        return False
    return normalized.get("reason") == PHASE_FAILURE_REASON


def _is_subjective_phase(phase: object) -> bool:
    label = str(getattr(phase, "label", "") or "").lower()
    if "subjective" in label or "review" in label:
        return True
    run_name = str(getattr(getattr(phase, "run", None), "__name__", "") or "").lower()
    return run_name == "phase_subjective_review"


def _phase_selected_for_profile(
    phase: object, *, include_slow: bool, profile: str
) -> bool:
    skip_slow = not include_slow or profile == "ci"
    if skip_slow and getattr(phase, "slow", False):
        return False
    if profile in {"objective", "ci"}:
        return not _is_subjective_phase(phase)
    return True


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
        normalized = _reduced_normalized(payload)
        if normalized is None:
            continue
        detector_id = _coverage_detector_id(detector, normalized)
        if detector_id:
            reduced.add(detector_id)
    return frozenset(reduced)


def declared_detector_ids(
    lang: LangRun | None, *, include_slow: bool = True, profile: str = "full"
) -> frozenset[str]:
    """Detector ids this scan's selected phase set declares.

    Mirrors the phase selection in ``engine/scan.py``: slow phases drop
    when ``include_slow`` is false or the profile is ``ci``; subjective
    phases drop under ``objective``/``ci`` profiles. A phase that omits
    ``detector_ids`` contributes nothing — its label is never mapped to
    a detector id here, so a crashed undeclared phase cannot confirm a
    detector through carryover (the merge intersects with this set).
    Partial runtimes without ``phases`` read as declaring nothing.
    """
    if lang is None:
        return frozenset()
    phases = getattr(lang, "phases", None)
    if not phases:
        return frozenset()
    declared: set[str] = set()
    for phase in phases:
        if not _phase_selected_for_profile(
            phase, include_slow=include_slow, profile=profile
        ):
            continue
        declared.update(_phase_declared_ids(phase))
    return frozenset(declared)


def _seed_coverage_records(lang: LangRun, coverage_map: dict[str, Any]) -> None:
    existing = list(coverage_map.items())
    coverage_map.clear()
    for detector, payload in existing:
        normalized = normalize_coverage_record(payload)
        if normalized is None:
            continue
        normalized["detector"] = _coerce_text(detector) or normalized["detector"]
        record_detector_coverage(lang, normalized)

    for raw in lang.scan_coverage_prerequisites():
        record_detector_coverage(lang, raw)

    # Tree-sitter losses no phase can report: when the extras are absent the
    # tree-sitter phases were never registered, so nothing runs to record
    # their absence (the grammar-unavailable path only fires under an
    # installed pack). Synthesize the records from the same declared surface
    # the "Not available" capability report reads, so the persisted coverage
    # and the stderr line cannot disagree about a detector that never ran.
    for raw in treesitter_extras_coverage_records(lang):
        record_detector_coverage(lang, raw)


def _reduced_coverage_copies(
    coverage_map: dict[str, Any],
) -> list[DetectorCoverageRecord]:
    return [
        dict(payload)
        for payload in coverage_map.values()
        if isinstance(payload, dict) and payload.get("status") == "reduced"
    ]


def seed_runtime_coverage_warnings(lang: LangRun | None) -> list[DetectorCoverageRecord]:
    """Seed runtime coverage from preflight records and rebuild warnings.

    Prerequisites go through the same recorder phases use, so a prerequisite
    and a later phase loss for one detector merge into one canonical record
    instead of becoming two. The warning list is rebuilt in place -- the scan
    runtime holds this list as its preflight channel -- from every reduced
    record in the map, including records written before seeding.
    """
    if lang is None:
        return []

    coverage_map = getattr(lang, "detector_coverage", None)
    warnings = getattr(lang, "coverage_warnings", None)
    if not isinstance(coverage_map, dict):
        return warnings if isinstance(warnings, list) else []

    _seed_coverage_records(lang, coverage_map)

    projected = _reduced_coverage_copies(coverage_map)
    if isinstance(warnings, list):
        warnings[:] = projected
        return warnings
    return projected


def _persisted_detectors(lang: LangRun) -> dict[str, DetectorCoverageRecord]:
    detectors: dict[str, DetectorCoverageRecord] = {}
    coverage_map = getattr(lang, "detector_coverage", None)
    if not isinstance(coverage_map, dict):
        return detectors
    for detector, payload in coverage_map.items():
        normalized = normalize_coverage_warning(payload)
        if normalized is None:
            continue
        detector_id = _coverage_detector_id(detector, normalized)
        if not detector_id:
            continue
        normalized["detector"] = detector_id
        detectors[detector_id] = normalized
    return detectors


def _coverage_rollup(
    detectors: dict[str, DetectorCoverageRecord],
) -> tuple[list[DetectorCoverageRecord], str, float]:
    warnings: list[DetectorCoverageRecord] = [
        payload.copy()
        for payload in detectors.values()
        if payload.get("status") == "reduced"
    ]
    if not warnings:
        return warnings, "full", 1.0
    confidence = min(
        coerce_float(entry.get("confidence"), default=1.0) for entry in warnings
    )
    return warnings, "reduced", confidence


def _ensure_scan_coverage(state: state_mod.StateModel) -> dict[str, Any]:
    coverage: object = state.setdefault("scan_coverage", {})
    if not isinstance(coverage, dict):
        coverage = {}
        state["scan_coverage"] = coverage
    return coverage


def _record_sequence(record: object) -> int | None:
    if not isinstance(record, dict):
        return None
    sequence = record.get("coverage_seq")
    if isinstance(sequence, int) and not isinstance(sequence, bool):
        return sequence
    return None


def _next_coverage_sequence(coverage: dict[str, Any]) -> int:
    next_sequence = 1
    for record in coverage.values():
        sequence = _record_sequence(record)
        if sequence is not None:
            next_sequence = max(next_sequence, sequence + 1)
    return next_sequence


def persist_scan_coverage(
    state: state_mod.StateModel,
    lang: LangRun | None,
) -> None:
    """Persist detector coverage confidence for the active language scan.

    ``detectors`` is canonical and keyed by detector id: every payload is
    normalized and stamped with its map key. ``warnings`` is derived here as
    copies of the reduced records in insertion order -- the runtime warning
    list is never persisted, so a stale, duplicate, or orphan entry cannot
    outlive the canonical record it was supposed to mirror.
    """
    if lang is None:
        return

    detectors = _persisted_detectors(lang)
    warnings, status, confidence = _coverage_rollup(detectors)
    coverage = _ensure_scan_coverage(state)
    next_sequence = _next_coverage_sequence(coverage)

    coverage[lang.name] = {
        "status": status,
        "confidence": rounded_confidence(confidence, status=status),
        "detectors": detectors,
        "warnings": warnings,
        "external_test_file_count": coerce_int(
            getattr(lang, "external_test_file_count", 0), default=0
        ),
        "coverage_seq": next_sequence,
        "updated_at": state_mod.utc_now(),
    }


def _declared_phase_ids(lang: object) -> set[str]:
    declared: set[str] = set()
    for phase in getattr(lang, "phases", None) or ():
        declared.update(_phase_declared_ids(phase))
    return declared


def _phase_failure_ids(
    coverage: dict[str, Any], declared: set[str]
) -> frozenset[str]:
    unexecuted: set[str] = set()
    for detector, payload in coverage.items():
        detector_id = _coverage_detector_id(detector, payload)
        if detector_id not in declared:
            continue
        if _is_phase_failure(payload):
            unexecuted.add(detector_id)
    return frozenset(unexecuted)


def unexecuted_detector_ids(lang: LangRun | None) -> frozenset[str]:
    """Real detector ids left unconfirmed by a crashed phase this scan.

    A crashed phase records reduced coverage under each declared id (or
    under its label when it declares none). Only declared ids count
    here: the label key is never an id, and the merge additionally
    intersects carryover with the declared set, so an undeclared
    crashed phase cannot confirm anything. Partial runtimes without
    coverage read as empty.
    """
    if lang is None:
        return frozenset()
    coverage = getattr(lang, "detector_coverage", None)
    if not isinstance(coverage, dict):
        return frozenset()
    return _phase_failure_ids(coverage, _declared_phase_ids(lang))


_COVERAGE_READ_LOSS_DETECTOR = "test_coverage"
_COVERAGE_READ_LOSS_REASON = "unreadable_files"


def _record_coverage_read_loss(
    lang: object, loss: CoverageReadLoss | None
) -> None:
    """Report the coverage files a scan could not read as reduced coverage.

    ``read_coverage_file`` lives inside the heuristics, which have no channel
    to the scan's coverage report; the ledger ``track_coverage_read_loss``
    opens is that channel and this is where it is drained.  Without the drain
    a scan that read only part of its population persisted the same
    ``status: full / confidence: 1.0`` as one that read all of it, and the
    files it could not open simply stopped being untested -- the score rose by
    the amount of the code it had never looked at.

    The framework's recorder owns both channels: it merges the record with a
    hook-degradation record already held under this detector, writes the
    canonical ``detector_coverage`` entry, and reconciles the runtime warning
    list in place.
    """
    if loss is None or not loss.failures:
        return

    paths = sorted(loss.failures)
    kinds = ", ".join(sorted({loss.failures[path] for path in paths}))
    count = len(paths)
    record = DetectorCoverageStatus(
        detector=_COVERAGE_READ_LOSS_DETECTOR,
        status="reduced",
        confidence=loss.confidence,
        summary=(
            f"{count} file{'s' if count != 1 else ''} could not be read for test "
            f"coverage ({kinds}); first: {paths[0]}."
        ),
        impact=(
            "Test health is measured over the files that could be read, so "
            "untested code in these files is not counted against the score."
        ),
        remediation="Fix the file permissions or remove the broken path, then rescan.",
        reason=_COVERAGE_READ_LOSS_REASON,
    )
    record_detector_coverage(lang, record)


__all__ = [
    "coerce_float",
    "coerce_int",
    "declared_detector_ids",
    "normalize_coverage_warning",
    "persist_scan_coverage",
    "reduced_detector_ids",
    "unexecuted_detector_ids",
    "seed_runtime_coverage_warnings",
]
