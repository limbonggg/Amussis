"""Malformed persisted previous dimension scores never abort scan_complete."""

from __future__ import annotations

from amussis.engine._state.progression import build_scan_complete_event


def test_scan_complete_ignores_non_mapping_previous_dimension_entries() -> None:
    state = {
        "dimension_scores": {"python": {"score": 80.0, "strict": 80.0}},
        "issues": {},
        "stats": {},
    }
    for malformed in (None, 12.5, ["strict"]):
        event = build_scan_complete_event(
            state,
            {"new": 0},
            lang="python",
            phase_before=None,
            phase_after=None,
            execution_summary=None,
            prev_dimension_scores={"python": malformed},
        )
        assert "dimension_deltas" not in event["payload"], malformed

    event = build_scan_complete_event(
        state,
        {"new": 0},
        lang="python",
        phase_before=None,
        phase_after=None,
        execution_summary=None,
        prev_dimension_scores={"python": {"score": 40.0, "strict": 40.0}},
    )
    assert event["payload"]["dimension_deltas"] == {"python": 40.0}
