"""Regression coverage for non-dict values persisted under dict-typed keys.

``ensure_state_defaults`` runs inside ``load_state``; a corrupt value persisted
as ``null``/``[]``/``5`` under a mapping key previously flowed to the first
``.items()``/``.get()`` reader and raised ``AttributeError``. These tests pin
the coerce-at-boundary behavior for persisted mappings.
"""

from __future__ import annotations

import pytest

from amussis.engine._state.schema import (
    RepairReport,
    ensure_state_defaults,
)


def _state(**overrides) -> dict:
    state = {
        "version": 1,
        "work_items": {},
        "dimension_scores": {},
        "subjective_assessments": {},
        "assessment_import_audit": [],
    }
    state.update(overrides)
    return state


def _item(issue_id: str, **overrides) -> dict:
    item = {
        "id": issue_id,
        "detector": "smells",
        "file": "a.py",
        "status": "open",
        "confidence": "high",
        "summary": "s",
        "detail": {},
    }
    item.update(overrides)
    return item


@pytest.mark.parametrize("bad", [None, [], 5, "x"])
class TestOptionalMappingKeysCoerce:
    def test_dimension_scores(self, bad) -> None:
        state = _state(dimension_scores=bad)
        ensure_state_defaults(state)
        assert state["dimension_scores"] == {}

    def test_subjective_assessments(self, bad) -> None:
        state = _state(subjective_assessments=bad)
        ensure_state_defaults(state)
        assert state["subjective_assessments"] == {}

    def test_review_cache(self, bad) -> None:
        state = _state(review_cache=bad)
        ensure_state_defaults(state)
        assert state["review_cache"] == {}

    def test_potentials(self, bad) -> None:
        state = _state(potentials=bad)
        ensure_state_defaults(state)
        assert state["potentials"] == {}


def test_non_dict_optional_key_is_recorded_in_the_repair_report() -> None:
    report = RepairReport()
    state = _state(dimension_scores=None, subjective_assessments=[])
    ensure_state_defaults(state, report=report)
    assert state["dimension_scores"] == {}
    assert state["subjective_assessments"] == {}
    assert set(report.replaced) >= {"dimension_scores", "subjective_assessments"}


@pytest.mark.parametrize("bad", [{}, 7, "x"])
def test_assessment_import_audit_non_list_becomes_a_list(bad) -> None:
    state = _state(assessment_import_audit=bad)
    ensure_state_defaults(state)
    assert isinstance(state["assessment_import_audit"], list)


def test_assessment_import_audit_null_means_absent() -> None:
    """``null`` is the absent sentinel here: the sole production writer
    (``append_assessment_import_audit``) resets a non-list before appending,
    so ``ensure_state_defaults`` deliberately preserves ``None``."""
    state = _state(assessment_import_audit=None)
    ensure_state_defaults(state)
    assert state["assessment_import_audit"] is None


def test_work_item_string_detail_is_normalized_not_dropped() -> None:
    """A legacy string ``detail`` becomes ``{"suggestion": str}`` per the
    ``_normalize_issue_detail`` contract; discarding it would lose the note."""
    state = _state(work_items={"i1": _item("i1", detail="rename the helper")})
    ensure_state_defaults(state)
    assert state["work_items"]["i1"]["detail"] == {"suggestion": "rename the helper"}


def test_work_item_non_dict_non_string_detail_becomes_empty() -> None:
    state = _state(work_items={"i1": _item("i1", detail=[1, 2])})
    ensure_state_defaults(state)
    assert state["work_items"]["i1"]["detail"] == {}


@pytest.mark.parametrize("key", ["resolution_attestation", "wontfix_snapshot"])
def test_work_item_non_dict_nested_mapping_is_dropped(key) -> None:
    state = _state(work_items={"i1": _item("i1", **{key: 5})})
    ensure_state_defaults(state)
    assert key not in state["work_items"]["i1"]


def test_scan_history_entry_null_dimension_scores_means_not_captured() -> None:
    """``None`` inside a ``scan_history`` entry is the "no snapshot recorded"
    sentinel — same convention as ``subjective_integrity`` — so it stays."""
    state = _state(scan_history=[{"timestamp": "t", "dimension_scores": None}])
    ensure_state_defaults(state)
    assert state["scan_history"][0]["dimension_scores"] is None


def test_scan_history_entry_non_dict_scores_coerced() -> None:
    state = _state(scan_history=[{"timestamp": "t", "dimension_scores": 5}])
    ensure_state_defaults(state)
    assert state["scan_history"][0]["dimension_scores"] == {}


def test_codebase_metrics_nested_counts_are_coerced_per_language() -> None:
    """A numeric string is a measurement; readers sum these fields directly."""
    state = _state(
        codebase_metrics={
            "python": {
                "total_files": "12",
                "total_loc": "900",
                "total_directories": 2,
            },
            "rust": {"total_files": 1, "total_loc": 100, "total_directories": 1},
        }
    )
    report = RepairReport()

    ensure_state_defaults(state, report=report)

    assert state["codebase_metrics"] == {
        "python": {"total_files": 12, "total_loc": 900, "total_directories": 2},
        "rust": {"total_files": 1, "total_loc": 100, "total_directories": 1},
    }
    assert ("codebase_metrics.python", "total_files") in report.fields_fixed


def test_codebase_metrics_unreadable_count_is_dropped_and_reported() -> None:
    """An unreadable field is unknown, never a silent zero in the aggregate."""
    state = _state(
        codebase_metrics={
            "python": {"total_files": "many", "total_loc": 10, "total_directories": 2}
        }
    )
    report = RepairReport()

    ensure_state_defaults(state, report=report)

    assert state["codebase_metrics"]["python"] == {
        "total_loc": 10,
        "total_directories": 2,
    }
    assert "codebase_metrics.python.total_files" in report.replaced


def test_codebase_metrics_non_mapping_language_entry_becomes_empty_mapping() -> None:
    """Every reader already coerces a non-dict language entry to ``{}`` —
    normalization makes the persisted shape match what readers see."""
    state = _state(
        codebase_metrics={"python": {"total_files": 3}, "rust": ["junk"]}
    )
    report = RepairReport()

    ensure_state_defaults(state, report=report)

    assert state["codebase_metrics"] == {
        "python": {"total_files": 3},
        "rust": {},
    }
    assert "codebase_metrics.rust" in report.replaced


def test_codebase_metrics_flat_legacy_counts_are_coerced_in_place() -> None:
    """The flat shape is live input, not corruption: the holistic review door
    reads ``codebase_metrics["total_files"]`` as a fallback source, so
    normalization must coerce the value, never erase the key."""
    state = _state(
        codebase_metrics={"total_files": "12", "total_loc": 900, "total_directories": 2}
    )
    report = RepairReport()

    ensure_state_defaults(state, report=report)

    assert state["codebase_metrics"] == {
        "total_files": 12,
        "total_loc": 900,
        "total_directories": 2,
    }
    assert ("codebase_metrics", "total_files") in report.fields_fixed


def test_codebase_metrics_flat_unreadable_count_is_dropped_and_reported() -> None:
    state = _state(codebase_metrics={"total_files": "many", "total_loc": 900})
    report = RepairReport()

    ensure_state_defaults(state, report=report)

    assert state["codebase_metrics"] == {"total_loc": 900}
    assert "codebase_metrics.total_files" in report.replaced


@pytest.mark.parametrize("declared", ["7", 7.0, " 7 "])
def test_a_readable_version_spelling_survives_defaults_seeding(declared) -> None:
    """The ladder reads these as v7; the defaults seeder must not reset them to 1."""
    state = _state()
    state["version"] = declared

    ensure_state_defaults(state)

    assert state["version"] == 7
