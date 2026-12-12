"""Persisted scan-coverage record shapes (contracts layer).

These are plain data carried inside the persisted state document
(``StateModel.scan_coverage``), so they live with the other state read
shapes at the contracts layer: state and scoring consumers name the
record without reaching outward into the language framework, and the
framework record alias below keeps one definition for both sides.

Stdlib only. No runtime imports.
"""

from __future__ import annotations

from typing import Literal, NotRequired, TypedDict

CoverageStatus = Literal["full", "reduced"]


class DetectorCoverageRecord(TypedDict, total=False):
    """One detector's canonical coverage record.

    Records live in :class:`ScanCoverageRecord` ``detectors`` keyed by the
    registered detector id, never by a phase display label. Repeated losses for
    one detector merge into a single record: ``status`` is ``reduced`` if any
    contributor was reduced, ``confidence`` is the lowest seen, and every
    non-empty explanatory field is retained. The shared recorder normalizes a
    record before writing it.
    """

    detector: str
    status: CoverageStatus
    confidence: float
    summary: str
    impact: str
    remediation: str
    tool: str
    reason: str


class ScanCoverageRecord(TypedDict, total=False):
    """Persisted scan-level coverage snapshot for one language run.

    ``detectors`` is canonical: one merged :class:`DetectorCoverageRecord` per
    registered detector id. ``warnings`` is a projection of it computed at
    persistence time -- exactly one copy of every ``reduced`` record, none for a
    ``full`` one, in ``detectors`` insertion order. The runtime warning list is
    never an independent evidence source. ``status``/``confidence`` roll up the
    reduced detectors (lowest confidence), or read ``full`` / ``1.0`` when none
    is reduced.
    """

    status: CoverageStatus
    confidence: float
    detectors: dict[str, DetectorCoverageRecord]
    warnings: list[DetectorCoverageRecord]
    external_test_file_count: int
    coverage_seq: int
    updated_at: str


__all__ = [
    "CoverageStatus",
    "DetectorCoverageRecord",
    "ScanCoverageRecord",
]
