"""Wiring reduced detector coverage into the scan merge guard (B2).

The helper and ``merge_scan_results`` are exercised with a fake language run so
the test pins the value the scan passes to ``MergeScanOptions`` without a real
language pipeline.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from types import SimpleNamespace

from amussis.app.commands.scan import workflow
from amussis.app.commands.scan.coverage import reduced_detector_ids
from amussis.app.commands.scan.workflow import ScanRuntime, merge_scan_results
from amussis.state import empty_state


_UNSET = object()


class _FakeLang:
    """Small stand-in for a LangRun with only the coverage surface wired."""

    def __init__(self, detector_coverage):
        self.name = "python"
        self.zone_map = None
        self.semantic_corrections = {}
        self.detector_coverage = detector_coverage
        self.coverage_warnings = []
        self.external_test_file_count = 0


def _runtime(*, detector_coverage=None, lang=_UNSET):
    lang_obj = _FakeLang(detector_coverage or {}) if lang is _UNSET else lang
    return ScanRuntime(
        args=argparse.Namespace(force_resolve=False),
        state_path=None,
        state=empty_state(),
        path=Path("."),
        config={},
        lang=lang_obj,
        lang_label="python",
        profile="full",
        effective_include_slow=False,
        zone_overrides=None,
    )


def _capture_merge(monkeypatch, runtime):
    captured = {}

    def fake_merge_scan(state, issues, options=None):
        captured["options"] = options
        return {
            "new": 0,
            "auto_resolved": 0,
            "reopened": 0,
            "total_current": 0,
            "suspect_detectors": [],
            "chronic_reopeners": [],
            "skipped_other_lang": 0,
            "resolved_out_of_scope": 0,
            "ignored": 0,
            "ignore_patterns": 0,
            "raw_issues": 0,
            "suppressed_pct": 0.0,
        }

    monkeypatch.setattr(workflow, "merge_scan", fake_merge_scan)
    monkeypatch.setattr(
        workflow,
        "mutate_state",
        lambda fn, path=None, **kwargs: fn(runtime.state),
    )
    monkeypatch.setattr(workflow, "save_state", lambda *args, **kwargs: None)
    monkeypatch.setattr(workflow, "_reconcile_plan_post_scan", lambda rt: None)
    monkeypatch.setattr(workflow, "get_exclusions", lambda: ())
    monkeypatch.setattr(workflow, "get_project_root", lambda: Path("/tmp/project"))
    monkeypatch.setattr(
        workflow, "load_scan_false_positive_skip_ids", lambda path: frozenset()
    )
    return captured


def test_reduced_detector_ids_normalizes_status_and_confidence():
    lang = _FakeLang(
        {
            "unused": {"detector": "unused", "status": "reduced", "confidence": 0.0},
            "smells": {"detector": "smells", "status": "reduced", "confidence": 1.0},
            # A confidence below 1.0 downgrades an otherwise "full" record.
            "security": {"detector": "security", "status": "full", "confidence": 0.4},
            "logs": {"detector": "logs", "status": "full", "confidence": 1.0},
            "cycles": "not-a-coverage-record",
        }
    )

    assert reduced_detector_ids(lang) == frozenset({"unused", "smells", "security"})


def test_reduced_detector_ids_uses_the_mapping_key_as_the_registry_id():
    # The mapping is keyed by the registry detector id; a phase label in the
    # payload must not leak into the merge guard.
    lang = _FakeLang(
        {"unused": {"detector": "phase_unused", "status": "reduced", "confidence": 0.0}}
    )

    assert reduced_detector_ids(lang) == frozenset({"unused"})


def test_reduced_detector_ids_without_a_language_run_is_empty():
    assert reduced_detector_ids(None) == frozenset()


def test_merge_scan_results_passes_normalized_reduced_ids(monkeypatch):
    runtime = _runtime(
        detector_coverage={
            "unused": {"detector": "unused", "status": "reduced", "confidence": 0.0},
            "smells": {"detector": "smells", "status": "full", "confidence": 1.0},
            "security": {"detector": "security", "status": "full", "confidence": 0.4},
        }
    )
    captured = _capture_merge(monkeypatch, runtime)

    merge_scan_results(runtime, [], {"unused": 0}, None)

    options = captured["options"]
    assert isinstance(options, workflow.MergeScanOptions)
    assert options.unconfirmed_detectors == frozenset({"unused", "security"})
    # The persisted coverage channel must name the same reduced detectors the
    # merge guard blocks.
    detectors = runtime.state["scan_coverage"]["python"]["detectors"]
    persisted_reduced = {
        detector
        for detector, payload in detectors.items()
        if payload.get("status") == "reduced"
    }
    assert persisted_reduced == options.unconfirmed_detectors


def test_merge_scan_results_passes_empty_set_for_full_coverage(monkeypatch):
    runtime = _runtime(
        detector_coverage={
            "unused": {"detector": "unused", "status": "full", "confidence": 1.0}
        }
    )
    captured = _capture_merge(monkeypatch, runtime)

    merge_scan_results(runtime, [], {"unused": 0}, None)

    assert captured["options"].unconfirmed_detectors == frozenset()


def test_merge_scan_results_without_a_language_run_passes_empty_set(monkeypatch):
    runtime = _runtime(detector_coverage={}, lang=None)
    captured = _capture_merge(monkeypatch, runtime)

    merge_scan_results(runtime, [], {"unused": 0}, None)

    assert captured["options"].unconfirmed_detectors == frozenset()


def test_reduced_detector_ids_tolerates_a_partial_language_run():
    # Older fixtures model a LangRun with only name/zone_map. Missing coverage
    # metadata means "no known gap", not an AttributeError.
    partial = SimpleNamespace(name="python", zone_map=None)

    assert reduced_detector_ids(partial) == frozenset()


def test_merge_scan_results_tolerates_a_partial_language_run(monkeypatch):
    # Mirrors tests/commands/test_app_canonical_skip_freshness.py, whose fake
    # LangRun has no detector_coverage and which stubs _persist_scan_coverage.
    runtime = _runtime(lang=SimpleNamespace(name="python", zone_map=None))
    captured = _capture_merge(monkeypatch, runtime)
    monkeypatch.setattr(workflow, "_persist_scan_coverage", lambda *args: None)

    merge_scan_results(runtime, [], {"orphaned": 10}, None)

    assert captured["options"].unconfirmed_detectors == frozenset()
