"""``score_attribution`` is persisted history data and must be declared/repaired.

``_append_scan_history`` has written the field since attribution was added,
but ``ScanHistoryEntry`` did not declare it and the load-time repair left a
non-mapping value in place. The entry contract now names the field and the
repair keeps only a mapping.
"""

from __future__ import annotations

from amussis.engine._state.schema import (
    empty_state,
    normalize_and_repair,
)
from amussis.engine.contracts.state_types import ScanHistoryEntry


def test_scan_history_entry_declares_score_attribution() -> None:
    assert "score_attribution" in ScanHistoryEntry.__annotations__


def test_a_valid_attribution_survives_normalization() -> None:
    attribution = {
        "mode": "lenient",
        "net_delta": 1.5,
        "top_movers": [{"detector": "cycles", "effect": -1.5}],
    }
    state = empty_state()
    state["scan_history"] = [
        {"timestamp": "2026-04-01T00:00:00+00:00", "score_attribution": attribution}
    ]

    normalize_and_repair(state)

    assert state["scan_history"][0]["score_attribution"] == attribution


def test_a_malformed_attribution_is_dropped_on_load() -> None:
    state = empty_state()
    state["scan_history"] = [
        {"timestamp": "2026-04-01T00:00:00+00:00", "score_attribution": "not-a-map"}
    ]

    report = normalize_and_repair(state)

    assert state["scan_history"][0]["score_attribution"] is None
    assert ("scan_history[0]", "score_attribution") in report.fields_fixed
