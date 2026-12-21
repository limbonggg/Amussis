"""Persist external-test evidence as disclosure, never as reduced confidence."""

from __future__ import annotations

from types import SimpleNamespace

from amussis.app.commands.scan.coverage import persist_scan_coverage
from amussis.engine._state.persistence import load_state, save_state
from amussis.engine._state.schema import empty_state


def _lang(**changes):
    return SimpleNamespace(
        name="python",
        detector_coverage={},
        coverage_warnings=[],
        **changes,
    )


def test_external_test_count_survives_persistence_without_reducing_confidence():
    lang = _lang(external_test_file_count=3)
    state: dict = {}

    persist_scan_coverage(state, lang)

    coverage = state["scan_coverage"]["python"]
    assert coverage["external_test_file_count"] == 3
    assert coverage["status"] == "full"
    assert coverage["confidence"] == 1.0
    assert coverage["warnings"] == []


def test_non_mapping_prior_coverage_is_replaced_and_the_record_lands():
    lang = _lang()
    state: dict = {"scan_coverage": []}

    persist_scan_coverage(state, lang)

    assert isinstance(state["scan_coverage"], dict)
    assert "python" in state["scan_coverage"]


def test_runtime_without_the_count_persists_zero():
    state: dict = {}

    persist_scan_coverage(state, _lang())

    assert state["scan_coverage"]["python"]["external_test_file_count"] == 0


def test_legacy_scan_coverage_without_external_count_roundtrips(tmp_path):
    state = empty_state()
    state["scan_coverage"] = {
        "python": {
            "status": "full",
            "confidence": 1.0,
            "detectors": {},
            "warnings": [],
            "updated_at": "2026-01-01T00:00:00+00:00",
        }
    }
    state_path = tmp_path / "state.json"

    save_state(state, state_path)
    loaded = load_state(state_path)

    assert loaded["scan_coverage"] == state["scan_coverage"]
    assert "external_test_file_count" not in loaded["scan_coverage"]["python"]
