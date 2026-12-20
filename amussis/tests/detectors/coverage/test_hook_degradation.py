"""Tests for detector-hook degradation reporting (Batch 5).

Two failure modes make the test-coverage detector silently fall back to generic
heuristics, and only one of them is a real problem:

* the language has no hook — normal, must stay silent;
* the hook module failed to load, or the hook raised on a file — the detector's
  output is then wrong in a measurable direction (every file looks testable, so
  the untested count inflates) and the scan has to say so.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from amussis.engine.detectors.test_coverage.mapping import imports as mapping_imports
from amussis.engine.detectors.test_coverage import _lang_loader as lang_loader_mod
from amussis.engine.detectors.test_coverage import heuristics as heuristics_mod
from amussis.engine.detectors.test_coverage.degradation import (
    MAX_REPORTED_FILES,
    HookDegradationTracker,
    hook_degradation_tracker,
    note_hook_execution_failure,
    note_hook_load_failure,
)
from amussis.engine.hook_registry import HookResolution
from amussis.app.commands.scan.reporting import integrity_report as integrity_report_mod
from amussis.languages._framework.base import shared_phases_review as review_mod


def test_tracker_keeps_first_error_and_counts_every_lookup() -> None:
    tracker = HookDegradationTracker()

    tracker.note_load_failure("python", "ImportError: boom")
    tracker.note_load_failure("python", "ImportError: later")

    assert tracker.load_failures == {"python": "ImportError: boom"}
    assert tracker.load_failure_counts == {"python": 2}
    assert tracker.degraded is True


def test_tracker_caps_reported_files_but_keeps_the_count() -> None:
    tracker = HookDegradationTracker()

    for index in range(MAX_REPORTED_FILES + 4):
        tracker.note_execution_failure("has_inline_tests", f"src/mod_{index}.py")

    assert len(tracker.execution_failures["has_inline_tests"]) == MAX_REPORTED_FILES
    assert tracker.execution_failure_counts["has_inline_tests"] == MAX_REPORTED_FILES + 4


def test_tracker_records_batch_failure_without_a_file() -> None:
    tracker = HookDegradationTracker()

    tracker.note_execution_failure("expand_direct_test_targets")

    assert tracker.execution_failure_counts == {"expand_direct_test_targets": 1}
    assert tracker.execution_failures == {"expand_direct_test_targets": []}


def test_tracker_is_clean_by_default() -> None:
    assert HookDegradationTracker().degraded is False


def test_note_helpers_are_noop_without_a_tracker() -> None:
    """Recording outside a phase must not raise or leak state."""
    assert note_hook_load_failure("python", "boom") is None
    assert note_hook_execution_failure("has_inline_tests", "src/a.py") is None
    assert HookDegradationTracker().degraded is False


def test_tracker_does_not_leak_between_phases() -> None:
    with hook_degradation_tracker() as first:
        note_hook_load_failure("python", "boom")

    with hook_degradation_tracker() as second:
        pass

    assert first.degraded is True
    assert second.degraded is False


def test_load_helper_reports_unavailable_hook(monkeypatch) -> None:
    monkeypatch.setattr(
        lang_loader_mod,
        "resolve_lang_hook",
        lambda *_args, **_kwargs: HookResolution(
            None, "unavailable", "python", "test_coverage", error="ImportError: boom"
        ),
    )

    with hook_degradation_tracker() as tracker:
        assert heuristics_mod._load_lang_test_coverage_module("python") is None

    assert tracker.load_failures == {"python": "ImportError: boom"}


def test_mapping_imports_returns_none_instead_of_object_stand_in(monkeypatch) -> None:
    """5.2: the ``or object()`` coercion is gone; ``None`` is the honest value."""
    monkeypatch.setattr(
        lang_loader_mod,
        "resolve_lang_hook",
        lambda *_args, **_kwargs: HookResolution(None, "absent", "php", "test_coverage"),
    )

    assert mapping_imports._load_lang_test_coverage_module("php") is None
    assert (
        mapping_imports._discover_additional_test_mapping_files({"tests/a_test.php"}, set())
        == set()
    )


def _lang() -> SimpleNamespace:
    return SimpleNamespace(name="python", detector_coverage={}, zone_map=object())


def test_load_failure_record_matches_the_contract() -> None:
    lang = _lang()
    tracker = HookDegradationTracker()
    tracker.note_load_failure("python", "ImportError: boom")

    review_mod._record_test_coverage_degradation(lang, tracker)

    record = lang.detector_coverage["test_coverage"]
    assert record["detector"] == "test_coverage"
    assert record["status"] == "reduced"
    assert record["confidence"] == 0.5
    assert record["reason"] == "hook_load_failed"
    assert record["tool"] == ""
    assert "ImportError: boom" in record["summary"]
    assert record["impact"]
    assert record["remediation"]


def test_execution_failure_record_names_the_first_files() -> None:
    lang = _lang()
    tracker = HookDegradationTracker()
    tracker.note_execution_failure("has_inline_tests", "src/a.py")
    tracker.note_execution_failure("has_inline_tests", "src/b.py")

    review_mod._record_test_coverage_degradation(lang, tracker)

    record = lang.detector_coverage["test_coverage"]
    assert record["status"] == "reduced"
    assert record["reason"] == "hook_execution_failed"
    assert "src/a.py" in record["summary"]
    assert "src/b.py" in record["summary"]
    assert "2 files" in record["summary"]


def test_both_failure_modes_merge_into_one_detector_entry() -> None:
    """One record per detector per phase — never one per file."""
    lang = _lang()
    tracker = HookDegradationTracker()
    tracker.note_load_failure("python", "ImportError: boom")
    tracker.note_execution_failure("has_inline_tests", "src/a.py")

    review_mod._record_test_coverage_degradation(lang, tracker)

    assert list(lang.detector_coverage) == ["test_coverage"]
    record = lang.detector_coverage["test_coverage"]
    assert record["reason"] == "hook_execution_failed | hook_load_failed"

    reversed_lang = _lang()
    reversed_tracker = HookDegradationTracker()
    reversed_tracker.note_execution_failure("has_inline_tests", "src/a.py")
    reversed_tracker.note_load_failure("python", "ImportError: boom")
    review_mod._record_test_coverage_degradation(reversed_lang, reversed_tracker)
    assert (
        reversed_lang.detector_coverage["test_coverage"]["reason"]
        == record["reason"]
    ), "arrival order must not change the merged record"
    assert record["confidence"] == 0.5


def test_absent_hook_records_nothing() -> None:
    """Kill criterion 1: a language without the hook must stay silent."""
    lang = _lang()
    tracker = HookDegradationTracker()

    review_mod._record_test_coverage_degradation(lang, tracker)

    assert lang.detector_coverage == {}


def _stub_phase(monkeypatch, detect) -> None:
    monkeypatch.setattr(review_mod, "detect_test_coverage", detect)
    monkeypatch.setattr(review_mod, "_find_external_test_files", lambda *_a: set())
    monkeypatch.setattr(
        review_mod, "filter_entries", lambda _zones, entries, _detector: entries
    )
    monkeypatch.setattr(
        review_mod,
        "_entries_to_issues",
        lambda detector, entries, **_kwargs: [],
    )
    monkeypatch.setattr(review_mod, "_log_phase_summary", lambda *_a, **_k: None)


def test_phase_records_hook_load_failure(monkeypatch) -> None:
    monkeypatch.setattr(
        lang_loader_mod,
        "resolve_lang_hook",
        lambda *_args, **_kwargs: HookResolution(
            None, "unavailable", "python", "test_coverage", error="ImportError: boom"
        ),
    )

    def _detect(*_args, **_kwargs):
        heuristics_mod._load_lang_test_coverage_module("python")
        return [], 1

    _stub_phase(monkeypatch, _detect)
    lang = SimpleNamespace(
        name="python", zone_map=object(), dep_graph={"edges": []}, detector_coverage={}, complexity_map=None
    )

    review_mod.phase_test_coverage(Path("."), lang)

    assert lang.detector_coverage["test_coverage"]["reason"] == "hook_load_failed"


def test_phase_is_silent_when_hook_is_healthy(monkeypatch) -> None:
    monkeypatch.setattr(
        lang_loader_mod,
        "resolve_lang_hook",
        lambda *_args, **_kwargs: HookResolution(
            SimpleNamespace(has_testable_logic=lambda *_a: True),
            "ok",
            "python",
            "test_coverage",
        ),
    )

    def _detect(*_args, **_kwargs):
        heuristics_mod._load_lang_test_coverage_module("python")
        return [], 1

    _stub_phase(monkeypatch, _detect)
    lang = SimpleNamespace(
        name="python", zone_map=object(), dep_graph={"edges": []}, detector_coverage={}, complexity_map=None
    )

    review_mod.phase_test_coverage(Path("."), lang)

    assert lang.detector_coverage == {}


def test_degradation_renders_as_a_single_coverage_warning() -> None:
    """Kill criterion 2: one merged record must not fan out into many lines."""
    lang = _lang()
    tracker = HookDegradationTracker()
    for index in range(20):
        tracker.note_load_failure("python", "ImportError: boom")
        tracker.note_execution_failure("has_inline_tests", f"src/mod_{index}.py")

    review_mod._record_test_coverage_degradation(lang, tracker)
    state = {"scan_coverage": {"python": {"detectors": lang.detector_coverage}}}

    warnings = integrity_report_mod._coverage_reduction_warnings(
        state, SimpleNamespace(name="python")
    )

    assert len(warnings) == 1
    assert "test_coverage" in warnings[0]
