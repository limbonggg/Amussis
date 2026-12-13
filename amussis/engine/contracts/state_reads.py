"""State read port (contracts layer).

The small read-only surface every consumer cluster shares across the
`_state` package boundary: reaching the work-item mapping, asking where
the inventory came from, and preserving the subjective integrity
target across a rescore. Definitions live here, beside the document
shapes in :mod:`amussis.engine.contracts.state_types`, so queue,
scoring, plan, and review consumers depend on the L1 contract leaf
instead of the persistence-internal schema module. The schema
implementation re-exports these names for its own internal callers;
this module imports nothing from `_state`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from amussis.engine.contracts.issues import WorkItem
from amussis.engine.contracts.state_types import ScanMetadataModel, StateModel


def work_items_of(state: Mapping[str, Any]) -> dict[str, WorkItem]:
    """Return the canonical work-item mapping. Never returns a copy.

    This is the only sanctioned way to reach work items. ``state["issues"]`` is
    a legacy *on-disk* name handled exclusively by the schema migration.
    """
    items = state.get("work_items")
    return cast(dict[str, WorkItem], items) if isinstance(items, dict) else {}


def _coerce_scan_source(
    state: Mapping[str, Any],
    metadata: Mapping[str, Any] | None = None,
) -> str:
    raw_metadata = metadata if isinstance(metadata, Mapping) else state.get("scan_metadata")
    metadata_dict = raw_metadata if isinstance(raw_metadata, Mapping) else {}
    raw_source = metadata_dict.get("source")
    source = raw_source if isinstance(raw_source, str) else ""
    # A deferred (mid-queue) scan freezes ``last_scan`` at the previous
    # boundary scan; on a first-ever deferred scan there is no boundary
    # timestamp at all, and only its own marker proves a scan ran. Without
    # it the state reads as empty and plan reconstruction discards it.
    if (
        state.get("last_scan")
        or metadata_dict.get("last_deferred_scan")
        or metadata_dict.get("last_measurement_scan")
    ):
        return "scan"
    if source == "plan_reconstruction":
        return source
    return "empty"


def carry_measurement_metadata(
    normalized: ScanMetadataModel,
    metadata: Mapping[str, Any],
) -> None:
    """Carry fold-counter scan_metadata keys into ``normalized``.

    The schema rebuilds scan_metadata from scratch on every load; without
    this carry the freshness markers and the lifecycle fold counters are
    dropped on the first round-trip. Carries the deferred (mid-queue)
    family written now and the legacy measurement family written by the
    retired lane. Malformed values drop to absent.
    """
    last_measurement = metadata.get("last_measurement_scan")
    if isinstance(last_measurement, str) and last_measurement:
        normalized["last_measurement_scan"] = last_measurement
    measure_count = metadata.get("measure_only_scans_since_baseline")
    if isinstance(measure_count, int) and not isinstance(measure_count, bool) and measure_count > 0:
        normalized["measure_only_scans_since_baseline"] = measure_count
    last_deferred = metadata.get("last_deferred_scan")
    if isinstance(last_deferred, str) and last_deferred:
        normalized["last_deferred_scan"] = last_deferred
    deferred_count = metadata.get("deferred_scans_since_boundary")
    if isinstance(deferred_count, int) and not isinstance(deferred_count, bool) and deferred_count > 0:
        normalized["deferred_scans_since_boundary"] = deferred_count


def scan_source(state: Mapping[str, Any]) -> str:
    """Return the normalized source that backs the current runtime state."""
    metadata = state.get("scan_metadata")
    return _coerce_scan_source(state, metadata if isinstance(metadata, Mapping) else None)


def scan_metadata(state: Mapping[str, Any]) -> ScanMetadataModel:
    """Return normalized scan metadata for capability-aware command logic."""
    raw = state.get("scan_metadata")
    if isinstance(raw, Mapping):
        return cast(ScanMetadataModel, raw)
    if state.get("last_scan"):
        return {"source": "scan"}
    return {"source": "empty"}


def scan_inventory_available(state: Mapping[str, Any]) -> bool:
    """Whether command consumers can rely on the current issue inventory."""
    return scan_source(state) in {"scan", "plan_reconstruction"}


def scan_metrics_available(state: Mapping[str, Any]) -> bool:
    """Whether scan-derived metrics/timestamps are present."""
    return scan_source(state) == "scan"


def scan_reconstructed_issue_count(state: Mapping[str, Any]) -> int:
    """Return the number of issues reconstructed from a saved plan, if any."""
    if scan_source(state) != "plan_reconstruction":
        return 0
    metadata = scan_metadata(state)
    value = metadata.get("reconstructed_issue_count", 0)
    if isinstance(value, int) and not isinstance(value, bool):
        return max(0, value)
    return 0


def preserve_integrity_target(state: StateModel) -> float | None:
    """Extract the current subjective integrity target so recompute doesn't erase it."""
    raw_integrity = cast(object, state.get("subjective_integrity"))
    if not isinstance(raw_integrity, dict):
        return None
    integrity = raw_integrity
    raw = integrity.get("target_score")
    if raw is None:
        return None
    try:
        return max(0.0, min(100.0, float(raw)))
    except (TypeError, ValueError):
        return None


__all__ = [
    "preserve_integrity_target",
    "scan_inventory_available",
    "scan_metadata",
    "scan_metrics_available",
    "scan_reconstructed_issue_count",
    "scan_source",
    "work_items_of",
]
