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


def test_narrowed_first_scan_history_records_no_measured_scores() -> None:
    """An incomplete-only first scan must not persist display scores.

    ``empty_state`` seeds numeric 0 placeholders; the history/progression
    writers record the measured snapshot, so an incomplete-only scan reads
    None (unavailable) even when a dirty detector leaves dimension rows.
    Raw partial numbers remain in the stored state and drill-down.
    """
    from amussis.engine._state.merge import MergeScanOptions, merge_scan
    from amussis.engine._state.progression_events import (
        build_plan_checkpoint_event,
    )

    def _checkpoint_scores(state: dict) -> dict:
        event = build_plan_checkpoint_event(
            state=state,
            plan={},
            phase_before="scan",
            phase_after="scan",
            trigger="scan",
            source_command="scan",
        )
        return event["payload"]["scores"]

    clean = empty_state()
    merge_scan(
        clean,
        [],
        MergeScanOptions(
            lang="python", scan_path="src/cleanzone", potentials={"unused": 10}
        ),
    )
    latest = clean["scan_history"][-1]
    assert latest["overall_score"] is None
    assert latest["objective_score"] is None
    assert latest["strict_score"] is None
    assert latest["verified_strict_score"] is None
    assert _checkpoint_scores(clean) == {
        "overall": None,
        "objective": None,
        "strict": None,
        "verified_strict": None,
    }

    dirty = empty_state()
    merge_scan(
        dirty,
        [
            {
                "id": "i1",
                "file": "src/cleanzone/a.py",
                "detector": "unused",
                "status": "open",
                "confidence": "high",
                "tier": 1,
                "summary": "x",
                "zone": "production",
            }
        ],
        MergeScanOptions(
            lang="python", scan_path="src/cleanzone", potentials={"unused": 10}
        ),
    )
    assert dirty["scan_history"][-1]["strict_score"] is None
    assert _checkpoint_scores(dirty)["strict"] is None
    assert dirty["strict_score"] == 90.0
    assert dirty["dimension_scores"]
