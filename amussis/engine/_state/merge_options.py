"""Shared configuration for merging a scan into persisted state."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class MergeScanOptions:
    """Configuration bundle for merging a scan into persisted state."""

    lang: str | None = None
    scan_path: str | None = None
    force_resolve: bool = False
    canonical_false_positive_ids: frozenset[str] = frozenset()
    exclude: tuple[str, ...] = ()
    attested_excludes: tuple[str, ...] = ()
    potentials: dict[str, int] | None = None
    merge_potentials: bool = False
    codebase_metrics: dict[str, Any] | None = None
    include_slow: bool = True
    ignore: list[str] | None = None
    ignore_metadata: dict[str, Any] | None = None
    subjective_integrity_target: float | None = None
    project_root: str | None = None
    zone_map: Any | None = None
    semantic_corrections: dict[str, dict[str, str]] | None = None
    unconfirmed_detectors: frozenset[str] = frozenset()
    #: Detector ids this scan's selected phase set declares. Clean-zero
    #: carryover is intersected with it, so a detector deselected between
    #: scans is not confirmed from last scan's inventory. ``None`` falls
    #: back to the last recorded boundary set; an explicit empty set
    #: disables carryover.
    declared_detectors: frozenset[str] | None = None
    #: Detector ids a crashed phase could not confirm this scan, by real
    #: id (never phase label). Carryover excludes them even when the
    #: declared set includes them: declaring a phase's ids does not prove
    #: a crashed run executed.
    unexecuted_detectors: frozenset[str] = frozenset()
    record_scan: bool = True
    import_merge: bool = False
    deferred: bool = False
    scan_profile: str | None = None
    scoped_files: frozenset[str] | None = None
    partial_scope_label: str | None = None
