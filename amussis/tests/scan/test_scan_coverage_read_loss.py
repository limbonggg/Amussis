"""A scan that could not read part of its population must say so.

``read_coverage_file`` runs inside the test-coverage heuristics, which have no
channel to the scan's coverage report.  ``track_coverage_read_loss`` opens a
ledger around generation and ``_record_coverage_read_loss`` drains it before the
merge, so the gap reaches both places a gap has to reach:

* ``detector_coverage`` -> ``persist_scan_coverage`` -> the persisted
  ``scan_coverage`` record, which is what lowers the score confidence;
* ``coverage_warnings`` -> the post-scan "Score Integrity" print.

Before the drain existed, an unreadable file simply left the measured
population.  ``scan_coverage`` still read ``full / 1.0`` and the score was
computed over whatever remained -- a scan that measured three quarters of a tree
reported the confidence of one that measured all of it.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis.app.commands.scan.cmd import _record_coverage_read_loss
from amussis.app.commands.scan.coverage import persist_scan_coverage
from amussis.app.commands.scan.reporting.integrity_report import (
    _coverage_reduction_warnings,
)
from amussis.engine.detectors.test_coverage.io import CoverageReadLoss


def _lang(**overrides) -> SimpleNamespace:
    """The two attributes the drain writes, as a plain runtime stand-in."""
    base: dict = {
        "name": "python",
        "detector_coverage": {},
        "coverage_warnings": [],
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def _loss(attempted: set[str], failures: dict[str, str]) -> CoverageReadLoss:
    return CoverageReadLoss(attempted=attempted, failures=failures)


# ── The drain ──────────────────────────────────────────────────────────────


def test_a_clean_scan_records_nothing() -> None:
    """No loss, no warning: the ledger must not manufacture degradation."""
    lang = _lang()
    _record_coverage_read_loss(lang, _loss({"a.py", "b.py"}, {}))

    assert lang.detector_coverage == {}
    assert lang.coverage_warnings == []


def test_an_unopened_scope_records_nothing() -> None:
    lang = _lang()
    _record_coverage_read_loss(lang, None)
    assert lang.detector_coverage == {}
    assert lang.coverage_warnings == []


def test_the_loss_becomes_a_reduced_test_coverage_record() -> None:
    lang = _lang()
    _record_coverage_read_loss(
        lang,
        _loss(
            {"/p/a.py", "/p/bad.py", "/p/broken.py"},
            {"/p/bad.py": "UnicodeDecodeError", "/p/broken.py": "FileNotFoundError"},
        ),
    )

    record = lang.detector_coverage["test_coverage"]
    assert record["status"] == "reduced"
    assert record["reason"] == "unreadable_files"
    # 1 of 3 read.
    assert record["confidence"] == pytest.approx(0.33)
    assert "2 files could not be read for test coverage" in record["summary"]
    # The kinds are sorted, so the summary does not depend on read order.
    assert "FileNotFoundError, UnicodeDecodeError" in record["summary"]
    # The summary names one path so the operator has somewhere to start.
    assert "/p/bad.py" in record["summary"]


def test_a_single_unreadable_file_uses_the_singular() -> None:
    lang = _lang()
    _record_coverage_read_loss(lang, _loss({"/p/a.py", "/p/bad.py"}, {"/p/bad.py": "OSError"}))

    assert "1 file could not be read" in lang.detector_coverage["test_coverage"]["summary"]


def test_the_record_goes_to_both_channels() -> None:
    """``detector_coverage`` lowers the score; ``coverage_warnings`` prints it.

    The tree-sitter parse recorder writes both for the same reason, and a gap
    visible in only one channel is a gap the operator never sees.
    """
    lang = _lang()
    _record_coverage_read_loss(lang, _loss({"/p/a.py"}, {"/p/a.py": "OSError"}))

    assert lang.detector_coverage["test_coverage"]["status"] == "reduced"
    assert [w["detector"] for w in lang.coverage_warnings] == ["test_coverage"]
    assert lang.coverage_warnings[0]["reason"] == "unreadable_files"


def test_draining_twice_does_not_stack_duplicate_warnings() -> None:
    """One scan, one warning -- the same dedupe the framework recorders do."""
    lang = _lang()
    loss = _loss({"/p/a.py"}, {"/p/a.py": "OSError"})
    _record_coverage_read_loss(lang, loss)
    _record_coverage_read_loss(lang, loss)

    assert len(lang.coverage_warnings) == 1


def test_the_drain_merges_with_a_hook_degradation_record() -> None:
    """The phase can degrade twice for different reasons; neither may erase the
    other.  ``_record_detector_coverage`` merges by detector name, so the second
    write has to keep the first summary and take the lower confidence."""
    lang = _lang(
        detector_coverage={
            "test_coverage": {
                "detector": "test_coverage",
                "status": "reduced",
                "confidence": 0.5,
                "summary": "'has_inline_tests' hook raised on 3 files.",
                "impact": "",
                "remediation": "",
                "tool": "",
                "reason": "hook_execution_failed",
            }
        },
        coverage_warnings=[],
    )

    _record_coverage_read_loss(lang, _loss({"/p/a.py", "/p/b.py"}, {"/p/b.py": "OSError"}))

    record = lang.detector_coverage["test_coverage"]
    assert record["status"] == "reduced"
    assert record["confidence"] == pytest.approx(0.5)
    assert "hook raised" in record["summary"]
    assert "could not be read for test coverage" in record["summary"]


def test_a_runtime_without_the_attribute_is_left_alone() -> None:
    """The drain is called on whatever the runtime carries; a non-dict
    ``detector_coverage`` must not turn a scan into a crash."""
    lang = SimpleNamespace(name="python", detector_coverage=None, coverage_warnings=[])
    _record_coverage_read_loss(lang, _loss({"/p/a.py"}, {"/p/a.py": "OSError"}))

    assert lang.detector_coverage is None
    assert lang.coverage_warnings == []


# ── Downstream: persistence and the printed report ─────────────────────────


def test_the_record_survives_persist_scan_coverage() -> None:
    """A coverage record that is not persisted is still invisible to the score."""
    lang = _lang()
    _record_coverage_read_loss(
        lang, _loss({"/p/a.py", "/p/b.py", "/p/c.py", "/p/bad.py"}, {"/p/bad.py": "OSError"})
    )

    state: dict = {}
    persist_scan_coverage(state, lang)

    coverage = state["scan_coverage"]["python"]
    assert coverage["status"] == "reduced"
    assert coverage["confidence"] == pytest.approx(0.75)
    assert coverage["detectors"]["test_coverage"]["reason"] == "unreadable_files"
    assert any(
        w["detector"] == "test_coverage" and w["reason"] == "unreadable_files"
        for w in coverage["warnings"]
    ), coverage["warnings"]


def test_the_record_is_printed_in_the_score_integrity_block() -> None:
    lang = _lang()
    _record_coverage_read_loss(
        lang, _loss({"/p/a.py", "/p/bad.py"}, {"/p/bad.py": "UnicodeDecodeError"})
    )

    state: dict = {}
    persist_scan_coverage(state, lang)
    warnings = _coverage_reduction_warnings(state, lang)

    assert any(
        "Coverage reduced (test_coverage)" in line and "UnicodeDecodeError" in line
        for line in warnings
    ), warnings


def test_the_dimension_is_marked_reduced_by_the_scoring_layer() -> None:
    """The whole point: a partial measurement must not score as a full one."""
    from amussis.engine._scoring.state_coverage import (
        apply_scan_coverage_to_dimension_scores,
    )

    lang = _lang()
    _record_coverage_read_loss(
        lang, _loss({"/p/a.py", "/p/bad.py"}, {"/p/bad.py": "OSError"})
    )
    state: dict = {}
    persist_scan_coverage(state, lang)

    dimension_scores = {
        "Test health": {
            "score": 100.0,
            "detectors": {"test_coverage": {"potential": 10, "pass_rate": 1.0}},
        }
    }
    apply_scan_coverage_to_dimension_scores(state, dimension_scores=dimension_scores)

    assert dimension_scores["Test health"]["coverage_status"] == "reduced"
