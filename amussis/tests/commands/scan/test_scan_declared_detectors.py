"""Scan-side declared-detector plumbing into the merge gate.

The merge clean-zero carryover is bounded by the detector set the scan
actually selected. A crashed phase that omitted ``detector_ids`` must
not confirm its real detector through the label fallback, and a slow
phase deselected by profile must not confirm either.
"""

from __future__ import annotations

from types import SimpleNamespace

from amussis.app.commands.scan.coverage import declared_detector_ids
from amussis.app.commands.scan import workflow_reporting
from amussis.tests.commands.scan.test_scan_unconfirmed_detectors import (
    _capture_merge,
    _runtime,
)
from amussis.app.commands.scan.workflow_reporting import merge_scan_results


def _phase(label: str, detector_ids: tuple[str, ...] = (), *, slow: bool = False):
    return SimpleNamespace(label=label, detector_ids=detector_ids, slow=slow)


def _lang_with_phases(phases):
    lang = _runtime().lang
    lang.phases = phases
    return lang


def test_declared_detector_ids_unions_selected_phase_ids() -> None:
    lang = _lang_with_phases(
        [
            _phase("Rust build", ("cargo_error", "clippy_warning")),
            _phase("Smells", ("smells",)),
        ]
    )

    assert declared_detector_ids(lang) == frozenset(
        {"cargo_error", "clippy_warning", "smells"}
    )


def test_declared_detector_ids_omits_phases_without_detector_ids() -> None:
    lang = _lang_with_phases(
        [
            _phase("Rust build"),
            _phase("Smells", ("smells",)),
        ]
    )

    declared = declared_detector_ids(lang)

    assert declared == frozenset({"smells"})
    assert "Rust build" not in declared
    assert "cargo_error" not in declared


def test_declared_detector_ids_respects_slow_phase_exclusion() -> None:
    lang = _lang_with_phases(
        [
            _phase("Fast", ("fast_detector",)),
            _phase("Slow", ("slow_detector",), slow=True),
        ]
    )

    assert declared_detector_ids(lang, include_slow=False) == frozenset(
        {"fast_detector"}
    )
    assert declared_detector_ids(lang, include_slow=True) == frozenset(
        {"fast_detector", "slow_detector"}
    )


def test_declared_detector_ids_without_phases_is_empty() -> None:
    assert declared_detector_ids(None) == frozenset()
    assert declared_detector_ids(SimpleNamespace(name="python")) == frozenset()


def test_merge_scan_results_supplies_declared_detectors(monkeypatch) -> None:
    runtime = _runtime()
    runtime.lang.phases = [
        _phase("Rust build", ("cargo_error", "clippy_warning")),
        _phase("Smells", ("smells",)),
    ]
    runtime.effective_include_slow = False
    captured = _capture_merge(monkeypatch, runtime)

    merge_scan_results(runtime, [], {"clippy_warning": 1}, None)

    options = captured["options"]
    assert options.declared_detectors == frozenset(
        {"cargo_error", "clippy_warning", "smells"}
    )
