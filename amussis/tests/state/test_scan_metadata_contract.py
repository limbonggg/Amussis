"""The persisted scan-metadata contract must not advertise unwritten flags.

``ScanMetadataModel`` declared ``inventory_available`` and
``metrics_available``, but nothing ever wrote them: availability is derived
from ``source`` by ``scan_inventory_available``/``scan_metrics_available``.
A consumer reading the declared flags would see ``None`` for every real scan.
"""

from __future__ import annotations

from amussis.engine.contracts.state_reads import (
    scan_inventory_available,
    scan_metrics_available,
)
from amussis.engine._state.schema import ensure_state_defaults
from amussis.engine.contracts.state_types import ScanMetadataModel


def test_scan_metadata_model_does_not_promise_unwritten_availability_flags() -> None:
    assert "inventory_available" not in ScanMetadataModel.__annotations__
    assert "metrics_available" not in ScanMetadataModel.__annotations__


def test_legacy_availability_flags_are_dropped_and_predicates_stay_authoritative() -> None:
    state = {
        "last_scan": "2026-04-01T00:00:00+00:00",
        "scan_metadata": {
            "source": "scan",
            "inventory_available": False,
            "metrics_available": False,
        },
    }

    ensure_state_defaults(state)

    # v5: the legacy top-level ``last_scan`` folds into the per-language
    # entry (no language evidence on this document -> ``unknown``); the
    # unwritten availability flags stay dropped.
    assert state["scan_metadata"] == {
        "source": "scan",
        "unknown": {
            "scan_path": None,
            "last_scan": "2026-04-01T00:00:00+00:00",
            "scan_count": 0,
            "deferred_scans_since_boundary": 0,
            "last_deferred_scan": None,
        },
    }
    assert "last_scan" not in state
    assert scan_inventory_available(state) is True
    assert scan_metrics_available(state) is True
