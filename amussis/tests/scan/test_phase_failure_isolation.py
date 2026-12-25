"""One crashing detector phase must not abort the whole scan.

``_run_phases`` used to call ``phase.run`` unguarded, so any unexpected
exception escaped ``generate_issues`` before the merge: nothing was persisted
and the user got a raw traceback. A crashed phase is now isolated -- the
remaining phases still run, the scan still merges and persists, and the failure
is reported as a detector-coverage gap naming the phase and the exception.

The degraded run also has to exit non-zero: a partial scan that exits 0 is
indistinguishable from a complete one for every wrapper script.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from amussis.base.config import ConfigView

import pytest

import amussis.app.commands.scan.cmd as scan_cmd_mod
import amussis.engine.scan as scan_plan_mod
from amussis import state as state_mod
from amussis.app.commands.scan.cmd import _DegradedScanError
from amussis.app.commands.scan.workflow import ScanRuntime
from amussis.base.exception_sets import EXIT_FAILURE, CommandError
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.engine.scan import (
    PHASE_FAILURE_REASON,
    PlanScanOptions,
    generate_issues,
    phase_failures,
)
from amussis.languages._framework.base.types import DetectorPhase
from amussis.languages._framework.runtime_support.runtime import make_lang_run
from amussis.languages.python import PythonConfig

FAILING_LABEL = "Exploding detector"
FAILING_MESSAGE = "detector blew up"

def _finding_phase(
    label: str, detector: str, name: str, source: Path
) -> DetectorPhase:
    def _run(_path: Path, _lang: object):
        issue = state_mod.make_issue(
            detector,
            str(source),
            name,
            tier=2,
            confidence="high",
            summary=f"{label} finding",
        )
        return [issue], {detector: 1}

    return DetectorPhase(label, _run)

def _raising_phase(label: str = FAILING_LABEL) -> DetectorPhase:
    def _run(_path: Path, _lang: object):
        raise RuntimeError(FAILING_MESSAGE)

    return DetectorPhase(label, _run)

def _lang_run(phases: list[DetectorPhase]):
    config = PythonConfig()
    config.phases = phases
    config.zone_rules = []
    return make_lang_run(config)

def _write_sample(tmp_path: Path) -> None:
    (tmp_path / "sample.py").write_text("def f():\n    return 1\n", encoding="utf-8")

def test_a_crashing_phase_does_not_discard_other_phases_findings(tmp_path, capsys):
    _write_sample(tmp_path)
    run = _lang_run(
        [
            _finding_phase(
                "First", "structural", "first_finding", tmp_path / "sample.py"
            ),
            _raising_phase(),
            _finding_phase(
                "Third", "smells", "third_finding", tmp_path / "sample.py"
            ),
        ]
    )

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        issues, potentials = generate_issues(
            tmp_path,
            lang=run,
            options=PlanScanOptions(include_slow=False, profile="full"),
        )

    assert sorted(issue["summary"] for issue in issues) == [
        "First finding",
        "Third finding",
    ]
    assert potentials == {"structural": 1, "smells": 1}

    gap = run.detector_coverage[FAILING_LABEL]
    assert gap["status"] == "reduced"
    assert gap["confidence"] == 0.0
    assert gap["reason"] == PHASE_FAILURE_REASON
    assert FAILING_LABEL in gap["summary"]
    assert f"RuntimeError: {FAILING_MESSAGE}" in gap["summary"]
    assert any(
        entry.get("detector") == FAILING_LABEL
        and entry.get("reason") == PHASE_FAILURE_REASON
        for entry in run.coverage_warnings
    )

    stderr = capsys.readouterr().err
    assert f"{FAILING_LABEL} FAILED" in stderr
    assert f"RuntimeError: {FAILING_MESSAGE}" in stderr
    assert "Incomplete scan: 1 phase(s) failed" in stderr

def _silence_reporting(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace the human-facing report sinks; the scan pipeline stays real."""
    for name in (
        "show_diff_summary",
        "show_score_delta",
        "show_scorecard_subjective_measures",
        "show_score_model_breakdown",
        "show_dimension_deltas",
        "write_query",
        "print_llm_summary",
        "_print_plan_workflow_nudge",
    ):
        monkeypatch.setattr(scan_cmd_mod, name, lambda *args, **kwargs: None)
    monkeypatch.setattr(
        scan_cmd_mod,
        "show_post_scan_analysis",
        lambda *args, **kwargs: ([], {"headline": None, "actions": []}),
    )
    monkeypatch.setattr(
        scan_cmd_mod, "emit_scorecard_badge", lambda *args, **kwargs: (None, None)
    )

def _scan_runtime(tmp_path: Path, run) -> ScanRuntime:
    return ScanRuntime(
        args=SimpleNamespace(path=str(tmp_path), lang=None, force_resolve=False),
        state_path=tmp_path / "state.json",
        state=state_mod.empty_state(),
        path=tmp_path,
        config={"ignore": [], "needs_rescan": False, "holistic_max_age_days": 30},
        settings=ConfigView.from_mapping({"ignore": [], "needs_rescan": False, "holistic_max_age_days": 30}),
        lang=run,
        lang_label=" (python)",
        profile="full",
        effective_include_slow=True,
        zone_overrides=None,
    )

def _drive_cmd_scan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run):
    """Run the real ``cmd_scan`` with a pre-built runtime and real generation."""
    runtime = _scan_runtime(tmp_path, run)
    monkeypatch.setattr(scan_cmd_mod, "prepare_scan_runtime", lambda _args: runtime)
    monkeypatch.setattr(
        scan_cmd_mod.scan_preflight_mod, "scan_queue_preflight", lambda _args: None
    )
    _silence_reporting(monkeypatch)
    args = SimpleNamespace(path=str(tmp_path), by_language=False, force_resolve=False)
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        scan_cmd_mod.cmd_scan(args)
    return runtime

def test_degraded_scan_persists_findings_and_exits_failure(
    tmp_path, monkeypatch, capsys
):
    _write_sample(tmp_path)
    run = _lang_run(
        [
            _finding_phase(
                "First", "structural", "first_finding", tmp_path / "sample.py"
            ),
            _raising_phase(),
            _finding_phase(
                "Third", "smells", "third_finding", tmp_path / "sample.py"
            ),
        ]
    )

    with pytest.raises(CommandError) as excinfo:
        _drive_cmd_scan(tmp_path, monkeypatch, run)

    error = excinfo.value
    assert error.exit_code == EXIT_FAILURE
    assert "Scan degraded (python)" in str(error)
    assert FAILING_LABEL in str(error)
    assert f"RuntimeError: {FAILING_MESSAGE}" in str(error)
    assert "partial scan was persisted" in str(error)

    persisted = state_mod.load_state(tmp_path / "state.json")
    assert "structural::sample.py::first_finding" in persisted["issues"]
    assert "smells::sample.py::third_finding" in persisted["issues"]

    coverage = persisted["scan_coverage"]["python"]
    assert coverage["status"] == "reduced"
    assert coverage["detectors"][FAILING_LABEL]["reason"] == PHASE_FAILURE_REASON
    assert coverage["detectors"][FAILING_LABEL]["confidence"] == 0.0
    assert any(
        entry.get("detector") == FAILING_LABEL for entry in coverage["warnings"]
    )

    stderr = capsys.readouterr().err
    assert f"{FAILING_LABEL} FAILED" in stderr

def test_keyboard_interrupt_is_not_swallowed(tmp_path):
    """Cancellation is not a detector fault: Ctrl-C must still abort the scan."""

    def _interrupting(_path: Path, _lang: object):
        raise KeyboardInterrupt

    _write_sample(tmp_path)
    run = _lang_run([DetectorPhase("Interrupting", _interrupting)])

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        with pytest.raises(KeyboardInterrupt):
            generate_issues(
                tmp_path,
                lang=run,
                options=PlanScanOptions(include_slow=False, profile="full"),
            )

def test_prefetch_failure_does_not_abort_or_claim_lost_coverage(
    tmp_path, monkeypatch
):
    """Prefetch only overlaps work; its failure loses no findings."""

    def _boom(*_args, **_kwargs):
        raise OSError("prefetch thread unavailable")

    monkeypatch.setattr(scan_plan_mod, "prewarm_review_phase_detectors", _boom)
    _write_sample(tmp_path)
    run = _lang_run(
        [_finding_phase("First", "structural", "first_finding", tmp_path / "sample.py")]
    )

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        issues, _potentials = generate_issues(
            tmp_path,
            lang=run,
            options=PlanScanOptions(include_slow=False, profile="full"),
        )

    assert [issue["summary"] for issue in issues] == ["First finding"]
    assert phase_failures(run) == []

def test_the_gap_reaches_the_scan_report_not_only_stderr(
    tmp_path, monkeypatch, capsys
):
    """A later reader of the persisted state sees the reduced confidence too."""

    from amussis.app.commands.scan.reporting.integrity_report import (
        show_score_integrity,
    )

    _write_sample(tmp_path)
    run = _lang_run(
        [
            _finding_phase(
                "First", "structural", "first_finding", tmp_path / "sample.py"
            ),
            _raising_phase(),
        ]
    )

    with pytest.raises(CommandError):
        _drive_cmd_scan(tmp_path, monkeypatch, run)
    capsys.readouterr()

    persisted = state_mod.load_state(tmp_path / "state.json")
    assert persisted["score_confidence"]["status"] == "reduced"

    show_score_integrity(persisted, {"ignored": 0, "ignore_patterns": 0})

    out = capsys.readouterr().out
    # One crashed phase is one reduced detector out of the three real
    # detectors (the synthetic subjective assessment carries no weight);
    # the weighted roll-up must not collapse to the failed phase's 0.0.
    assert "Score confidence reduced to 67%" in out
    assert FAILING_LABEL in out
    assert "33.3% of measured weight" in out


def test_by_language_sweep_still_scans_every_language(tmp_path, monkeypatch):
    """One degraded language must not skip the rest of the sweep."""
    calls: list[str] = []
    failing = "Exploding detector"

    def _fake_cmd_scan(args):
        calls.append(args.lang)
        if args.lang == "first":
            raise _DegradedScanError(f"Scan degraded: {failing}")

    monkeypatch.setattr(
        scan_cmd_mod,
        "detect_present_languages_detailed",
        lambda _path: (["first", "second"], {}),
    )
    monkeypatch.setattr(scan_cmd_mod, "cmd_scan", _fake_cmd_scan)

    with pytest.raises(CommandError) as excinfo:
        scan_cmd_mod._cmd_scan_by_language(
            SimpleNamespace(path=str(tmp_path), by_language=True)
        )

    assert calls == ["first", "second"]
    assert excinfo.value.exit_code == EXIT_FAILURE
    assert failing in str(excinfo.value)


def test_clean_scan_still_exits_normally(tmp_path, monkeypatch):
    _write_sample(tmp_path)
    run = _lang_run(
        [_finding_phase("First", "structural", "first_finding", tmp_path / "sample.py")]
    )

    _drive_cmd_scan(tmp_path, monkeypatch, run)

    persisted = state_mod.load_state(tmp_path / "state.json")
    assert "structural::sample.py::first_finding" in persisted["issues"]
    assert persisted["scan_coverage"]["python"]["status"] == "full"
