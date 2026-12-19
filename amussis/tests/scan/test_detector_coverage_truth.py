"""Regression contract: detector-coverage truth end to end.

Recorders, persistence, status evidence and the first-scan headline must report
the same canonical detector truth, including unavailable detectors. These tests
pin behaviour the older implementation got wrong; each names the wrong
implementation it rejects.  They assert observable payloads (record contents,
warning cardinality, persisted projections, status documents, headline prose),
never source text or private call counts.

Covered:
* shared recorder parity, merge, dedupe and in-place warning ownership;
* review-style and language-specific recorder paths;
* preflight seeding parity and persistence projection from canonical detectors;
* phase-failure canonical detector ids, the human failure ledger, and the
  merge guard that must keep a sibling finding open;
* unavailable jscpd as reduced ``boilerplate_duplication``;
* terminal/plain/by-language status evidence;
* first-scan headline counts of issue-bearing canonical dimensions, including
  review/concerns ``detail.dimension`` and suppressed/closed/synthetic skips.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import amussis.app.commands.status.cmd as status_cmd_mod
import amussis.app.commands.status.render_io as render_io
import amussis.languages._framework.base.shared_phases_review as review_mod
from amussis.app.commands.scan.coverage import (
    persist_scan_coverage,
    reduced_detector_ids,
    seed_runtime_coverage_warnings,
)
from amussis.app.commands.status.render_io import StatusQueryRequest
from amussis.app.commands.status.summary import print_scan_completeness
from amussis.base.config import ConfigView
from amussis.engine.detectors.jscpd_adapter import JscpdResult
from amussis.engine.scan import (
    PHASE_FAILURE_REASON,
    _run_phases,
    phase_failures,
)
from amussis.intelligence.narrative.core import NarrativeContext, compute_narrative
from amussis.intelligence.narrative.headline import compute_headline
from amussis.languages._framework.base.shared_phases_helpers import (
    _record_detector_coverage,
)
from amussis.languages._framework.base.shared_phases_review import phase_signature
from amussis.languages._framework.base.types import (
    DetectorCoverageStatus,
    DetectorPhase,
    SignatureExtractionUnavailable,
)
from amussis.languages._framework.frameworks.phases import (
    _record_capability_degradation,
)
from amussis.languages._framework.generic_parts.tool_factories import (
    _record_tool_failure_coverage,
)
from amussis.languages._framework.generic_parts.tool_runner import ToolRunResult
from amussis.languages._framework.runtime_support.runtime import make_lang_run
from amussis.languages._framework.treesitter.phases import _record_grammar_unavailable
from amussis.languages._framework.treesitter.types import GrammarUnavailable
from amussis.languages.python import PythonConfig
from amussis.languages.python.detectors import import_linter_adapter
from amussis.languages.python.detectors.import_linter_adapter import (
    ImportLinterResult,
    ImportLinterRunStatus,
)
from amussis.languages.python.phases_quality import phase_layer_violation
from amussis.state import MergeScanOptions, empty_state, merge_scan


def _lang():
    """A real LangRun, so accessor/list semantics are the shipped ones."""
    return make_lang_run(PythonConfig())


def _record(detector: str = "smells", **overrides) -> DetectorCoverageStatus:
    fields = {
        "detector": detector,
        "status": "reduced",
        "confidence": 0.5,
        "summary": "summary",
        "impact": "impact",
        "remediation": "remediation",
        "tool": "tool",
        "reason": "reason",
    }
    fields.update(overrides)
    return DetectorCoverageStatus(**fields)


def _persist(lang) -> dict:
    state: dict = {}
    persist_scan_coverage(state, lang)
    return state["scan_coverage"][lang.name]


def _assert_runtime_parity(lang) -> None:
    """Exactly one warning per reduced detector, byte-for-byte equal."""
    reduced = {
        detector: payload
        for detector, payload in lang.detector_coverage.items()
        if payload.get("status") == "reduced"
    }
    assert len(lang.coverage_warnings) == len(reduced), lang.coverage_warnings
    for warning in lang.coverage_warnings:
        detector = warning.get("detector")
        assert detector in reduced, warning
        assert warning == reduced[detector], (warning, reduced[detector])


def _assert_persisted_parity(persisted: dict) -> None:
    """Persisted warnings are the reduced projection of persisted detectors."""
    reduced = {
        detector: payload
        for detector, payload in persisted["detectors"].items()
        if payload.get("status") == "reduced"
    }
    assert len(persisted["warnings"]) == len(reduced), persisted["warnings"]
    assert len({warning["detector"] for warning in persisted["warnings"]}) == len(
        persisted["warnings"]
    )
    for warning in persisted["warnings"]:
        assert warning == reduced[warning["detector"]], (
            warning,
            reduced[warning["detector"]],
        )


def _issue(
    issue_id: str,
    detector: str,
    *,
    file: str = "src/a.py",
    status: str = "open",
    lang: str = "python",
) -> dict:
    now = "2026-01-01T00:00:00+00:00"
    return {
        "id": issue_id,
        "detector": detector,
        "file": file,
        "tier": 3,
        "confidence": "medium",
        "summary": "s",
        "detail": {},
        "status": status,
        "note": None,
        "first_seen": now,
        "last_seen": now,
        "resolved_at": None,
        "reopen_count": 0,
        "lang": lang,
    }


def _raising_phase(detector_ids: tuple[str, ...]) -> DetectorPhase:
    def _run(_path, _lang):
        raise RuntimeError("kaboom")

    return DetectorPhase("Code smells", _run, detector_ids=detector_ids)


def test_recorder_publishes_one_warning_for_reduced_and_none_for_full() -> None:
    """Kills: recorder that only writes ``detector_coverage``."""
    lang = _lang()
    _record_detector_coverage(lang, _record("smells", summary="reduced gap"))
    _record_detector_coverage(
        lang,
        _record("security", status="full", confidence=1.0, summary="complete"),
    )

    assert lang.detector_coverage["security"]["status"] == "full"
    assert len(lang.coverage_warnings) == 1
    assert lang.coverage_warnings == [lang.detector_coverage["smells"]]
    _assert_runtime_parity(lang)


def test_recorder_downgrades_full_status_with_low_confidence() -> None:
    """Kills: runtime ``full`` record that persistence later normalizes to reduced."""
    lang = _lang()
    _record_detector_coverage(
        lang,
        _record("exports", status="full", confidence=0.5, summary="partial"),
    )

    record = lang.detector_coverage["exports"]
    assert record["status"] == "reduced"
    assert record["confidence"] == 0.5
    assert lang.coverage_warnings == [record]

    persisted = _persist(lang)
    assert persisted["detectors"]["exports"]["status"] == "reduced"
    assert persisted["warnings"] == [persisted["detectors"]["exports"]]


def test_recorder_merges_explanatory_fields_and_replaces_warning() -> None:
    """Kills: overwrite-first-record, append-second-warning, or drop a field."""
    lang = _lang()
    _record_detector_coverage(
        lang,
        _record(
            "smells",
            confidence=0.7,
            summary="first summary",
            impact="first impact",
            remediation="first remediation",
            tool="tool-a",
            reason="reason-one",
        ),
    )
    _record_detector_coverage(
        lang,
        _record(
            "smells",
            confidence=0.4,
            summary="second summary",
            impact="",
            remediation="second remediation",
            tool="tool-b",
            reason="reason-two",
        ),
    )

    merged = lang.detector_coverage["smells"]
    assert merged["status"] == "reduced"
    assert merged["confidence"] == 0.4
    assert "first summary" in merged["summary"]
    assert "second summary" in merged["summary"]
    assert merged["summary"].count("first summary") == 1
    assert merged["impact"] == "first impact"
    assert "first remediation" in merged["remediation"]
    assert "second remediation" in merged["remediation"]
    assert "tool-a" in merged["tool"]
    assert "tool-b" in merged["tool"]
    assert "reason-one" in merged["reason"]
    assert "reason-two" in merged["reason"]
    assert len(lang.coverage_warnings) == 1
    assert lang.coverage_warnings[0] == merged
    _assert_runtime_parity(lang)


def test_recorder_accepts_a_mapping_record() -> None:
    """Kills: recorder that crashes or drops records supplied as mappings."""
    lang = _lang()
    mapping = {
        "detector": "dupes",
        "status": "reduced",
        "confidence": 0.25,
        "summary": "mapping record",
        "impact": "",
        "remediation": "",
        "tool": "",
        "reason": "mapping_reason",
    }

    _record_detector_coverage(lang, mapping)

    assert lang.detector_coverage["dupes"] == mapping
    assert lang.coverage_warnings == [mapping]
    _assert_runtime_parity(lang)


def test_review_signature_reduction_reaches_runtime_and_persisted_warnings(
    tmp_path,
) -> None:
    """Kills: review path that persists ``warnings=[]`` for a reduced detector."""

    def _unavailable(_path):
        raise SignatureExtractionUnavailable("tree-sitter parser unavailable")

    config = PythonConfig()
    config.extract_signature_functions = _unavailable
    lang = make_lang_run(config)

    issues, potentials = phase_signature(tmp_path, lang)

    assert issues == []
    assert potentials == {}
    record = lang.detector_coverage["signature"]
    assert record["status"] == "reduced"
    assert lang.coverage_warnings == [record]

    persisted = _persist(lang)
    assert persisted["detectors"]["signature"] == record
    assert persisted["warnings"] == [record]


def test_two_grammar_losses_for_one_detector_persist_one_merged_warning() -> None:
    """Kills: per-grammar warning append that leaves stale duplicate evidence."""
    lang = _lang()
    _record_grammar_unavailable(
        lang,
        detector="smells",
        label="AST smells",
        error=GrammarUnavailable("c"),
    )
    _record_grammar_unavailable(
        lang,
        detector="smells",
        label="AST smells",
        error=GrammarUnavailable("cpp", cause=RuntimeError("binding failed")),
    )

    merged = lang.detector_coverage["smells"]
    assert "'c'" in merged["summary"]
    assert "'cpp'" in merged["summary"]
    assert merged["confidence"] == 0.0
    assert len(lang.coverage_warnings) == 1
    assert lang.coverage_warnings[0] == merged

    persisted = _persist(lang)
    assert len(persisted["detectors"]) == 1
    assert persisted["warnings"] == [persisted["detectors"]["smells"]]
    _assert_persisted_parity(persisted)


def test_repeated_generic_tool_losses_keep_one_current_merged_warning() -> None:
    """Kills: replacing the detector record while leaving the first warning."""
    lang = _lang()
    _record_tool_failure_coverage(
        lang,
        detector="lint_id",
        label="Lint",
        result=ToolRunResult(entries=[], status="error", error_kind="tool_not_found"),
    )
    _record_tool_failure_coverage(
        lang,
        detector="lint_id",
        label="Lint",
        result=ToolRunResult(entries=[], status="error", error_kind="tool_timeout"),
    )

    merged = lang.detector_coverage["lint_id"]
    assert "tool_not_found" in merged["reason"]
    assert "tool_timeout" in merged["reason"]
    assert merged["confidence"] == 0.0
    assert len(lang.coverage_warnings) == 1
    assert lang.coverage_warnings[0] == merged
    _assert_runtime_parity(lang)


def test_repeated_framework_capability_losses_keep_one_current_merged_warning() -> None:
    """Kills: warning dedupe by detector that keeps the stale first payload."""
    lang = _lang()
    _record_capability_degradation(
        lang,
        detector="framework_smells",
        rule_id="rule-one",
        missing=["dep_graph"],
    )
    _record_capability_degradation(
        lang,
        detector="framework_smells",
        rule_id="rule-two",
        missing=["zone_map"],
    )

    merged = lang.detector_coverage["framework_smells"]
    assert "rule-one" in merged["summary"]
    assert "rule-two" in merged["summary"]
    assert len(lang.coverage_warnings) == 1
    assert lang.coverage_warnings[0] == merged
    _assert_runtime_parity(lang)


def test_repeated_import_linter_losses_keep_one_merged_warning(
    tmp_path, monkeypatch
) -> None:
    """Kills: language-specific manual append/dedupe keyed by (detector, reason)."""
    runs = iter(
        [
            ImportLinterResult(
                entries=[],
                status=ImportLinterRunStatus(state="missing_tool"),
            ),
            ImportLinterResult(
                entries=[],
                status=ImportLinterRunStatus(state="timeout"),
            ),
        ]
    )
    monkeypatch.setattr(
        import_linter_adapter,
        "detect_with_import_linter_result",
        lambda _path: next(runs),
    )
    lang = _lang()

    assert phase_layer_violation(tmp_path, lang) == ([], {})
    assert phase_layer_violation(tmp_path, lang) == ([], {})

    merged = lang.detector_coverage["layer_violation"]
    assert "not installed" in merged["summary"]
    assert "timed out" in merged["summary"]
    assert merged["confidence"] == 0.6
    assert len(lang.coverage_warnings) == 1
    assert lang.coverage_warnings[0] == merged

    persisted = _persist(lang)
    assert persisted["warnings"] == [persisted["detectors"]["layer_violation"]]
    _assert_persisted_parity(persisted)


def test_persistence_derives_warnings_from_canonical_detectors_only() -> None:
    """Kills: trusting a stale/duplicate/orphan runtime warning list."""
    lang = _lang()
    _record_detector_coverage(lang, _record("unused", summary="canonical unused gap"))
    _record_detector_coverage(lang, _record("smells", summary="canonical smells gap"))
    _record_detector_coverage(
        lang,
        _record("security", status="full", confidence=1.0, summary="complete"),
    )
    canonical_unused = dict(lang.detector_coverage["unused"])
    stale = dict(canonical_unused, confidence=0.1, summary="stale runtime payload")
    duplicate = dict(canonical_unused)
    orphan = {
        "detector": "ghost",
        "status": "reduced",
        "confidence": 0.1,
        "summary": "orphan payload",
        "impact": "",
        "remediation": "",
        "tool": "",
        "reason": "orphan",
    }
    full_warning = {
        "detector": "security",
        "status": "full",
        "confidence": 1.0,
        "summary": "",
        "impact": "",
        "remediation": "",
        "tool": "",
        "reason": "",
    }
    lang.coverage_warnings = [stale, duplicate, orphan, full_warning]

    persisted = _persist(lang)

    assert set(persisted["detectors"]) == {"unused", "smells", "security"}
    assert len(persisted["warnings"]) == 2
    by_detector = {warning["detector"]: warning for warning in persisted["warnings"]}
    assert set(by_detector) == {"unused", "smells"}
    assert by_detector["unused"] == persisted["detectors"]["unused"]
    assert by_detector["smells"] == persisted["detectors"]["smells"]
    assert "stale runtime payload" not in by_detector["unused"]["summary"]


def test_preflight_seeding_uses_recorder_parity_and_keeps_one_list() -> None:
    """Kills: seed that replaces the warning list or appends duplicate prerequisites."""
    prerequisites = [
        _record(
            "security",
            confidence=0.7,
            summary="bandit missing",
            impact="secret scan partial",
            remediation="install bandit",
            tool="bandit",
            reason="missing_dependency",
        ),
        _record(
            "security",
            confidence=0.4,
            summary="bandit timed out",
            impact="",
            remediation="",
            tool="",
            reason="timeout",
        ),
        _record(
            "test_coverage",
            status="full",
            confidence=1.0,
            summary="coverage complete",
        ),
    ]
    config = PythonConfig()
    config.scan_coverage_prerequisites = lambda: list(prerequisites)
    lang = make_lang_run(config)
    _record_detector_coverage(lang, _record("smells", summary="pre-existing gap"))

    seeded = seed_runtime_coverage_warnings(lang)

    assert seeded is lang.coverage_warnings
    merged = lang.detector_coverage["security"]
    assert merged["confidence"] == 0.4
    assert "bandit missing" in merged["summary"]
    assert "bandit timed out" in merged["summary"]
    assert lang.detector_coverage["test_coverage"]["status"] == "full"
    assert {warning["detector"] for warning in seeded} == {"security", "smells"}
    _assert_runtime_parity(lang)

    _record_detector_coverage(lang, _record("unused", confidence=0.0, summary="new gap"))
    assert seeded is lang.coverage_warnings
    assert {warning["detector"] for warning in seeded} == {
        "security",
        "smells",
        "unused",
    }
    persisted = _persist(lang)
    _assert_persisted_parity(persisted)


def test_multi_detector_phase_failure_records_ids_and_one_human_entry(
    tmp_path,
) -> None:
    """Kills: label-keyed coverage, one-record-per-label, or two human failures."""
    lang = _lang()

    issues, potentials = _run_phases(
        tmp_path, lang, [_raising_phase(("smells", "unused"))]
    )

    assert issues == []
    assert potentials == {}
    assert set(lang.detector_coverage) == {"smells", "unused"}
    for detector in ("smells", "unused"):
        record = lang.detector_coverage[detector]
        assert record["status"] == "reduced"
        assert record["reason"] == PHASE_FAILURE_REASON
    assert reduced_detector_ids(lang) == frozenset({"smells", "unused"})
    assert len(lang.coverage_warnings) == 2
    _assert_runtime_parity(lang)

    failures = phase_failures(lang)
    assert len(failures) == 1, failures
    rendered = json.dumps(failures, default=str)
    assert "Code smells" in rendered
    assert "RuntimeError" in rendered
    assert "kaboom" in rendered


def test_failed_phase_ids_block_sibling_absence_auto_resolution(tmp_path) -> None:
    """Kills: guard fed the prose label, letting a sibling confirm ``smells``."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    lang = _lang()
    _run_phases(tmp_path, lang, [_raising_phase(("smells",))])
    unconfirmed = reduced_detector_ids(lang)
    assert unconfirmed == frozenset({"smells"})

    def _merge(blocked_ids: frozenset[str]):
        state = empty_state()
        issue = _issue("smells::src/a.py::old", "smells", file="src/a.py")
        state["work_items"][issue["id"]] = issue
        diff = merge_scan(
            state,
            [],
            MergeScanOptions(
                lang="python",
                potentials={"smells": 10},
                project_root=str(tmp_path),
                unconfirmed_detectors=blocked_ids,
            ),
        )
        return diff, state["work_items"][issue["id"]]

    blocked_diff, blocked_record = _merge(unconfirmed)
    assert blocked_diff["auto_resolved"] == 0
    assert blocked_record["status"] == "open"

    control_diff, control_record = _merge(frozenset())
    assert control_diff["auto_resolved"] == 1
    assert control_record["status"] == "auto_resolved"


def test_phase_failures_falls_back_to_coverage_for_legacy_runtime() -> None:
    """Kills: ledger-only ``phase_failures`` that hides older/fake runtimes."""
    legacy = SimpleNamespace(
        detector_coverage={
            "Code smells": {
                "detector": "Code smells",
                "status": "reduced",
                "confidence": 0.0,
                "summary": "Detector phase 'Code smells' failed with RuntimeError: kaboom.",
                "impact": "",
                "remediation": "",
                "tool": "",
                "reason": PHASE_FAILURE_REASON,
            }
        },
        coverage_warnings=[],
    )

    failures = phase_failures(legacy)

    assert len(failures) == 1
    assert failures[0]["detector"] == "Code smells"


def test_unavailable_jscpd_records_reduced_boilerplate_coverage(
    tmp_path, monkeypatch
) -> None:
    """Kills: returning no record when ``detect_with_jscpd_result`` reports no entries."""
    config = PythonConfig()
    config.file_finder = lambda _path: []
    lang = make_lang_run(config)
    monkeypatch.setattr(
        review_mod,
        "detect_with_jscpd_result",
        lambda _path: JscpdResult(entries=None),
    )

    issues, potentials = review_mod.phase_boilerplate_duplication(tmp_path, lang)

    assert issues == []
    assert potentials == {}
    record = lang.detector_coverage["boilerplate_duplication"]
    assert record["status"] == "reduced"
    assert record["confidence"] == 0.0
    assert record["tool"] == "jscpd"
    assert record["reason"] == "jscpd_unavailable"
    assert str(record["summary"]).strip()
    assert str(record["impact"]).strip()
    assert str(record["remediation"]).strip()
    assert lang.coverage_warnings == [record]

    persisted = _persist(lang)
    assert persisted["status"] == "reduced"
    assert persisted["detectors"]["boilerplate_duplication"] == record
    assert persisted["warnings"] == [persisted["detectors"]["boilerplate_duplication"]]


def test_completed_empty_jscpd_report_stays_full(tmp_path, monkeypatch) -> None:
    """Control: a completed empty report is measured clean, not reduced."""
    config = PythonConfig()
    config.file_finder = lambda _path: []
    lang = make_lang_run(config)
    monkeypatch.setattr(
        review_mod,
        "detect_with_jscpd_result",
        lambda _path: JscpdResult(entries=[]),
    )

    issues, potentials = review_mod.phase_boilerplate_duplication(tmp_path, lang)

    assert issues == []
    assert potentials == {"boilerplate_duplication": 0}
    record = lang.detector_coverage.get("boilerplate_duplication")
    assert record is None or record.get("status") != "reduced"
    persisted = _persist(lang)
    assert persisted["status"] == "full"
    assert persisted["warnings"] == []


def test_refused_jscpd_records_refusal_remedy_not_generic_advice(
    tmp_path, monkeypatch
) -> None:
    """Kills: collapsing a consent refusal into the generic unavailable record.

    A refused jscpd is not missing or broken: the coverage record must carry
    the exact policy remedy, the refusal reason token, and files-not-measured
    impact at zero confidence — never "verify jscpd can run" advice.
    """
    config = PythonConfig()
    config.file_finder = lambda _path: []
    lang = make_lang_run(config)
    refusal = (
        "tool execution refused in --untrusted-project mode: this tool "
        "requires allowed capabilities (reads_project_config); rerun with "
        "--allow-tool-execution reads_project_config to allow it; the tool "
        "was not run"
    )
    monkeypatch.setattr(
        review_mod,
        "detect_with_jscpd_result",
        lambda _path: JscpdResult(entries=None, refusal=refusal),
    )

    issues, potentials = review_mod.phase_boilerplate_duplication(tmp_path, lang)

    assert issues == []
    assert potentials == {}
    record = lang.detector_coverage["boilerplate_duplication"]
    assert record["status"] == "reduced"
    assert record["confidence"] == 0.0
    assert record["tool"] == "jscpd"
    assert record["reason"] == "tool_execution_refused"
    assert record["remediation"] == refusal
    assert "refused" in record["summary"]
    assert "untrusted" in record["summary"]
    assert "Verify that jscpd can run" not in record["remediation"]
    assert str(record["impact"]).strip()
    assert lang.coverage_warnings == [record]

    persisted = _persist(lang)
    assert persisted["status"] == "reduced"
    assert persisted["detectors"]["boilerplate_duplication"] == record
    assert persisted["warnings"] == [persisted["detectors"]["boilerplate_duplication"]]


def _status_state(**fields) -> dict:
    state = empty_state()
    state["last_scan"] = "2026-11-28T00:00:00+00:00"
    state["scan_count"] = 1
    state["stats"] = {"open": 0}
    state["overall_score"] = 80.0
    state["objective_score"] = 78.0
    state["strict_score"] = 70.0
    state["verified_strict_score"] = 65.0
    state.update(fields)
    return state


def _coverage(confidence: float, detector: str) -> dict:
    return {
        "status": "reduced",
        "confidence": confidence,
        "detectors": {
            detector: {
                "detector": detector,
                "status": "reduced",
                "confidence": confidence,
            }
        },
        "warnings": [],
    }


def test_terminal_status_query_retains_coverage_evidence(monkeypatch) -> None:
    """Kills: terminal status query.json that drops the scan's coverage proof."""
    payloads: list[dict] = []
    monkeypatch.setattr(
        render_io, "write_query", lambda payload: payloads.append(payload)
    )
    scan_coverage = {"python": _coverage(0.5, "smells")}
    score_confidence = {"confidence": 0.5, "dimensions": ["Code quality"]}
    request = StatusQueryRequest(
        state=_status_state(
            scan_coverage=scan_coverage,
            score_confidence=score_confidence,
            codebase_metrics={},
        ),
        stats={"open": 0},
        by_tier={},
        dim_scores={},
        scorecard_dims=[],
        subjective_measures=[],
        suppression={},
        narrative={},
        ignores=[],
        overall_score=80.0,
        objective_score=78.0,
        strict_score=70.0,
        verified_strict_score=65.0,
    )

    render_io.write_status_query(request)

    assert len(payloads) == 1
    assert payloads[0]["scan_coverage"] == scan_coverage
    assert payloads[0]["score_confidence"] == score_confidence


def test_plain_status_json_retains_coverage_evidence(monkeypatch, capsys) -> None:
    """Kills: ``status --json`` envelope without ``scan_coverage``/``score_confidence``."""
    scan_coverage = {"python": _coverage(0.4, "unused")}
    score_confidence = {"confidence": 0.4, "dimensions": ["Code quality"]}
    state = _status_state(
        scan_coverage=scan_coverage, score_confidence=score_confidence
    )
    monkeypatch.setattr(
        status_cmd_mod,
        "command_runtime",
        lambda _args, **_kwargs: SimpleNamespace(
            state=state,
            config={},
            settings=ConfigView.from_mapping({}),
            state_path=None,
        ),
    )

    status_cmd_mod.cmd_status(SimpleNamespace(json=True))

    payload = json.loads(capsys.readouterr().out)
    assert payload["scan_coverage"] == scan_coverage
    assert payload["score_confidence"] == score_confidence


def test_by_language_status_json_carries_rows_and_envelope_keys(
    monkeypatch, capsys, tmp_path
) -> None:
    """Kills: by-language rows that lose each language's coverage evidence."""
    single = _status_state(
        scan_coverage={
            "python": _coverage(0.4, "unused"),
            "rust": _coverage(0.6, "clippy_warning"),
        },
        score_confidence={"confidence": 0.5, "dimensions": ["Code quality"]},
    )
    single["work_items"] = {
        "unused::src/a.py::x": {
            "id": "unused::src/a.py::x",
            "lang": "python",
            "status": "open",
            "detector": "unused",
            "file": "src/a.py",
            "tier": 1,
            "confidence": "high",
            "summary": "s",
        },
        "clippy::src/b.rs::y": {
            "id": "clippy::src/b.rs::y",
            "lang": "rust",
            "status": "open",
            "detector": "clippy",
            "file": "src/b.rs",
            "tier": 1,
            "confidence": "high",
            "summary": "s",
        },
    }
    single["scan_metadata"] = {
        "python": {
            "scan_count": 1,
            "last_scan": "2026-11-28T00:00:00+00:00",
            "scan_path": "src",
        },
        "rust": {
            "scan_count": 1,
            "last_scan": "2026-11-28T00:00:00+00:00",
            "scan_path": "src",
        },
    }
    (tmp_path / ".amussis").mkdir()
    (tmp_path / ".amussis" / "state.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("AMUSSIS_ROOT", str(tmp_path))
    monkeypatch.setattr(
        status_cmd_mod,
        "load_state_read_only",
        lambda path: single,
    )

    status_cmd_mod.cmd_status(SimpleNamespace(json=True, by_language=True))

    payload = json.loads(capsys.readouterr().out)
    rows = {row["language"]: row for row in payload["languages"]}
    assert rows["python"]["scan_coverage"] == {"python": _coverage(0.4, "unused")}
    assert rows["rust"]["scan_coverage"] == {"rust": _coverage(0.6, "clippy_warning")}
    # score_confidence is a whole-document measurement: every row carries
    # the doc's copy unchanged — per-language copies retired with the
    # per-language file layout
    assert rows["python"]["score_confidence"] == single["score_confidence"]
    assert rows["rust"]["score_confidence"] == single["score_confidence"]
    assert payload["scan_coverage"] == {}
    assert payload["score_confidence"] == {}


def test_terminal_status_discloses_reduced_coverage_and_stays_quiet_when_full(
    capsys,
) -> None:
    """Kills: baseline ``print_scan_completeness`` that never reads the evidence.

    The reduced state is persisted through the real projection, so the caveat
    is driven by ``scan_coverage`` exactly as a completed scan writes it.  The
    fully covered and absent states must stay silent: a clean scan gets no
    caveat and a missing mapping is not invented as a gap.
    """
    reduced_lang = _lang()
    _record_detector_coverage(
        reduced_lang, _record("smells", summary="reduced gap")
    )
    reduced_state = empty_state()
    persist_scan_coverage(reduced_state, reduced_lang)

    print_scan_completeness(reduced_state)
    rendered = capsys.readouterr().out

    assert "Reduced coverage" in rendered
    assert "python" in rendered
    assert "smells" in rendered

    full_lang = _lang()
    _record_detector_coverage(
        full_lang,
        _record("smells", status="full", confidence=1.0, summary="complete"),
    )
    full_state = empty_state()
    persist_scan_coverage(full_state, full_lang)

    print_scan_completeness(full_state)
    assert capsys.readouterr().out == ""

    print_scan_completeness(empty_state())
    assert capsys.readouterr().out == ""


_PLACEHOLDER_DIMENSIONS = {
    "lowest_dimensions": [
        {"name": "Architecture", "strict": 99.0, "failing": 0, "impact": 0.0},
        {"name": "Abstraction", "strict": 99.0, "failing": 0, "impact": 0.0},
        {"name": "Documentation", "strict": 99.0, "failing": 0, "impact": 0.0},
    ]
}


def _count_open_dimensions(issues: dict) -> int:
    """Call the v3 signal at the test site.

    The import stays inside the call: ``count_open_dimensions`` does not exist
    at baseline, and a module-level import would break collection for every
    other test in this file.  The test still fails at baseline for the missing
    API and for nothing else.
    """
    from amussis.intelligence.narrative.signals import count_open_dimensions

    return count_open_dimensions(issues)


def _dimension_issue(
    issue_id: str,
    detector: str,
    *,
    detail: dict | None = None,
    status: str = "open",
    suppressed: bool = False,
) -> dict:
    """An issue in the shape the scoped narrative scan sees."""
    issue = _issue(issue_id, detector, status=status)
    issue["detail"] = dict(detail or {})
    issue["suppressed"] = suppressed
    return issue


def _dimension_issues(*issues: dict) -> dict[str, dict]:
    return {issue["id"]: issue for issue in issues}


def _first_scan_headline(*, open_count: int, open_dimension_count: int) -> str:
    """Pass the measured count, with a three-row placeholder list as bait.

    The placeholder ``lowest_dimensions`` rows are deliberately non-empty: a
    headline that ignores ``open_dimension_count`` and falls back to them prints
    three dimensions and fails every case below.
    """
    headline = compute_headline(
        "first_scan",
        dict(_PLACEHOLDER_DIMENSIONS),
        {},
        None,
        None,
        None,
        None,
        {"open": open_count},
        [],
        open_dimension_count=open_dimension_count,
    )
    assert headline is not None
    return headline


def test_first_scan_zero_issues_omits_the_dimension_clause() -> None:
    """Kills: the baseline ``0 open issues across 3 dimensions`` placeholder lie."""
    headline = _first_scan_headline(open_count=0, open_dimension_count=0)

    assert "0 open issues" in headline, headline
    assert "issues detected" not in headline.lower(), headline
    assert "dimension" not in headline.lower(), headline
    assert "across" not in headline.lower(), headline


@pytest.mark.parametrize(
    ("open_count", "dimension_count", "expected"),
    [
        (2, 1, "2 open issues; 1 dimension affected"),
        (5, 2, "5 open issues; 2 dimensions affected"),
        (2, 0, "2 open issues"),
    ],
)
def test_first_scan_counts_issue_bearing_dimensions_honestly(
    open_count: int, dimension_count: int, expected: str
) -> None:
    """Kills: ``across`` wording, raw detector counts, or a lowest-dimensions fallback."""
    headline = _first_scan_headline(
        open_count=open_count, open_dimension_count=dimension_count
    )

    assert expected in headline, headline
    assert "across" not in headline.lower(), headline
    if dimension_count == 0:
        assert "dimension" not in headline.lower(), headline


def test_count_open_dimensions_dedupes_mechanical_detectors_per_dimension() -> None:
    """Kills: counting detectors (6) instead of distinct canonical dimensions (3)."""
    issues = _dimension_issues(
        _dimension_issue("smells::a", "smells"),
        _dimension_issue("unused::a", "unused"),
        _dimension_issue("flat_dirs::a", "flat_dirs"),
        _dimension_issue("security::a", "security"),
        _dimension_issue("cycles::a", "cycles"),
        _dimension_issue("structural::a", "structural"),
    )

    assert _count_open_dimensions(issues) == 3


def test_count_open_dimensions_reads_review_and_concern_detail() -> None:
    """Kills: skipping review/concerns or trusting raw detail strings.

    ``smells`` and the concern's ``code-quality`` are one canonical dimension;
    the review's ``Logic clarity`` is a second; ``Structure nav`` a third.
    """
    issues = _dimension_issues(
        _dimension_issue("smells::a", "smells"),
        _dimension_issue(
            "review::a", "review", detail={"dimension": "Logic clarity"}
        ),
        _dimension_issue(
            "concerns::a", "concerns", detail={"dimension": "code-quality"}
        ),
        _dimension_issue(
            "review::b", "review", detail={"dimension": "Structure nav"}
        ),
    )

    assert _count_open_dimensions(issues) == 3


def test_count_open_dimensions_skips_suppressed_closed_and_unmapped_items() -> None:
    """Kills: counting items that are not open evidence for a dimension."""
    issues = _dimension_issues(
        _dimension_issue("smells::suppressed", "smells", suppressed=True),
        _dimension_issue("security::resolved", "security", status="resolved"),
        _dimension_issue("dupes::wontfix", "dupes", status="wontfix"),
        _dimension_issue("review::no-dim", "review", detail={}),
        _dimension_issue(
            "concerns::blank", "concerns", detail={"dimension": " "}
        ),
        _dimension_issue("subjective::synthetic", "subjective_review"),
        _dimension_issue("unknown::unmapped", "unknown_detector"),
    )

    assert _count_open_dimensions(issues) == 0


def test_first_scan_narrative_wires_the_measured_dimension_count() -> None:
    """Kills: core computing the first-scan headline without the measured count.

    Two open issues share the Code quality dimension.  The shipped narrative
    must say one dimension affected; falling back to the three placeholder
    ``lowest_dimensions`` rows, to the detector count, or to the baseline
    ``across N dimensions`` wording all fail this assertion.
    """
    state = empty_state()
    state["stats"] = {"open": 2}
    state["work_items"] = _dimension_issues(
        _dimension_issue("narrative::smells", "smells"),
        _dimension_issue("narrative::unused", "unused"),
    )

    narrative = compute_narrative(
        state, NarrativeContext(lang="python", command="status")
    )

    headline = narrative["headline"]
    assert headline is not None
    assert "2 open issues; 1 dimension affected" in headline, headline
    assert "across" not in headline.lower(), headline
