"""The active coverage record must be ordered by a monotonic write stamp.

``updated_at`` has second-level precision, so a same-second re-scan of two
languages can tie. Dict insertion order then decides, and an existing key is
not moved when its value is replaced -- exactly the case where the language
just scanned must still win. ``persist_scan_coverage`` therefore stamps a
per-map ``coverage_seq`` that the selector prefers.
"""

from __future__ import annotations

from types import SimpleNamespace

import amussis.engine._scoring.state_coverage as coverage_mod
from amussis.app.commands.scan.coverage import persist_scan_coverage
from amussis.engine._state.schema import empty_state


def _lang(name: str) -> SimpleNamespace:
    return SimpleNamespace(
        name=name,
        detector_coverage={},
        external_test_file_count=0,
    )


def test_higher_sequence_wins_when_timestamps_tie() -> None:
    typescript = {
        "coverage_seq": 2,
        "updated_at": "2026-01-02T00:00:00+00:00",
        "detectors": {"smells": {"status": "full"}},
    }
    python = {
        "coverage_seq": 1,
        "updated_at": "2026-01-02T00:00:00+00:00",
        "detectors": {"security": {"status": "reduced"}},
    }
    state = {"scan_coverage": {"typescript": typescript, "python": python}}

    assert coverage_mod._active_scan_coverage(state) is typescript


def test_persist_scan_coverage_stamps_a_monotonic_sequence() -> None:
    state = empty_state()

    persist_scan_coverage(state, _lang("python"))
    persist_scan_coverage(state, _lang("typescript"))

    assert state["scan_coverage"]["python"]["coverage_seq"] == 1
    assert state["scan_coverage"]["typescript"]["coverage_seq"] == 2
