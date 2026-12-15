"""A refused supplemental ruff run must not read as a clean smell detector.

``ruff`` is optional, and the supplemental B/BLE/E/F/PGH/PLW/RUF/W rules are
the only check for their rule families. Before this suite existed,
``phase_smells`` read ``detect_with_ruff_smells(...) is None`` as "no
findings": nothing was recorded in the coverage channel, so a missing tool, a
timeout, a broken report or a failed execution all scored like a completed
clean run.

These tests drive the real seam and the real phase runner. A refusal must
record one reduced ``smells`` record plus one matching warning, keep the
custom detector's findings and potential, and leave the tolerant
``detect_with_ruff_smells(path) -> list[dict] | None`` contract untouched.
The seam also gates on the ruff module: default installs would otherwise launch
``python -m ruff`` without it and classify exit 1 with empty stdout as a parse
error instead of the absent dependency it is.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from amussis.app.commands.scan.coverage import persist_scan_coverage
from amussis.base.process_runner import BoundedCompletedProcess
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.languages.python.detectors.ruff_cli import RuffReport, _decode
from amussis.languages.python.detectors.ruff_smells import detect_with_ruff_smells
from amussis.languages.python.phases_quality import phase_smells

_RUN_CHECK = "amussis.languages.python.detectors.ruff_smells.ruff_cli.run_check"
_RUN_BOUNDED = "amussis.languages.python.detectors.ruff_cli.run_bounded"
_DETECT_SMELLS = "amussis.languages.python.phases_quality.smells_detector_mod.detect_smells"

_REFUSALS = (
    pytest.param(
        FileNotFoundError("ruff"),
        0,
        "",
        "missing_tool",
        "missing_dependency",
        0.6,
        "pip install ruff",
        id="missing-tool",
    ),
    pytest.param(
        subprocess.TimeoutExpired("ruff", 60),
        0,
        "",
        "timeout",
        "timeout",
        0.75,
        "manually",
        id="timeout",
    ),
    pytest.param(
        None,
        0,
        "not-json",
        "parse_error",
        "parse_error",
        0.75,
        "manually",
        id="parse-error",
    ),
    pytest.param(
        None,
        2,
        "",
        "execution_error",
        "execution_error",
        0.75,
        "manually",
        id="execution-error",
    ),
)


def _completed(*, returncode: int = 0, stdout: str = "") -> MagicMock:
    result = MagicMock()
    result.returncode = returncode
    result.stdout = stdout
    result.stderr = ""
    result.output_truncated = False
    result.stderr_truncated = False
    result.truncated = False
    return result


def _patch_ruff_run(exc, returncode: int, stdout: str):
    """Patch the ruff subprocess with the refusal or report under test."""
    if exc is not None:
        return patch(_RUN_BOUNDED, side_effect=exc)
    return patch(
        _RUN_BOUNDED,
        return_value=_completed(returncode=returncode, stdout=stdout),
    )


@contextmanager
def _ruff_module_present():
    """Open the availability gate so the seam actually attempts the mocked run.

    The gate is real product behavior: on a host without the ruff module the
    status seam must not launch. Tests that fake the subprocess open it
    explicitly, so they behave the same on every host. The shared stdlib
    attribute is patched rather than a module-local copy, so the target also
    resolves on the pre-fix tree, where ``ruff_smells`` does not import
    ``importlib`` yet.
    """
    with patch.object(importlib.util, "find_spec", return_value=object()):
        yield


def _lang() -> SimpleNamespace:
    return SimpleNamespace(
        name="python",
        detector_coverage={},
        coverage_warnings=[],
        zone_map=None,
    )


def _custom_entries(tmp_path) -> list[dict]:
    return [
        {
            "id": "long_function",
            "label": "Long function",
            "severity": "medium",
            "matches": [{"file": str(tmp_path / "app.py"), "line": 3}],
        }
    ]


def _ruff_diagnostic(tmp_path) -> dict:
    return {
        "code": "E722",
        "filename": str(tmp_path / "legacy.py"),
        "message": "Do not use bare `except`",
        "location": {"row": 7, "column": 0},
    }


def _run_seam(path):
    from amussis.languages.python.detectors.ruff_smells import (
        detect_with_ruff_smells_result,
    )

    return detect_with_ruff_smells_result(path)


def test_the_seam_runs_ruff_once_and_returns_the_typed_report(tmp_path):
    """A seam that shelled out twice, or dropped the report, would break the
    phase's guarantee that the coverage record describes the merged run."""
    report = RuffReport("timeout", detail="after 60s")

    with _ruff_module_present(), patch(_RUN_CHECK, return_value=report) as run_check:
        result = _run_seam(tmp_path)

    assert run_check.call_count == 1
    assert result.report is report
    assert result.entries is None


def test_the_status_seam_gates_a_missing_ruff_module(tmp_path):
    """Default installs have no ruff module. Launching ``python -m ruff``
    anyway exits 1 with empty stdout, which the decoder can only call a parse
    error; the gate must report the absent dependency it is, without
    launching, so the phase records missing_dependency and its install hint."""
    with patch.object(importlib.util, "find_spec", return_value=None), patch(
        _RUN_BOUNDED
    ) as run:
        result = _run_seam(tmp_path)

    assert run.call_count == 0
    assert result.report.status == "missing_tool"
    assert result.entries is None

    record = result.coverage()

    assert record is not None
    assert record.detector == "smells"
    assert record.status == "reduced"
    assert record.reason == "missing_dependency"
    assert record.confidence == 0.6
    assert "custom smell detectors still ran" in record.summary
    assert "pip install ruff" in record.remediation


def test_the_gate_treats_a_broken_spec_lookup_as_missing(tmp_path):
    """``find_spec`` can raise on a half-imported module; crashing the phase
    would be worse than reporting the dependency it could not verify."""
    broken_spec = patch.object(
        importlib.util, "find_spec", side_effect=ValueError("broken spec")
    )
    with broken_spec, patch(_RUN_BOUNDED) as run:
        result = _run_seam(tmp_path)

    assert run.call_count == 0
    assert result.report.status == "missing_tool"
    assert result.entries is None


@pytest.mark.parametrize(
    ("stdout", "returncode"),
    [
        ("", 1),
        ('[{"code": "E722"', 1),
        ("", 2),
    ],
    ids=["empty-stdout", "partial-payload", "nonzero-exit"],
)
@pytest.mark.parametrize(
    "stderr",
    [
        f"{sys.executable}: No module named ruff\n",
        f"{sys.executable}: No module named 'ruff'\n",
        f"{sys.executable}: Error while finding module specification for 'ruff' "
        "(ModuleNotFoundError: No module named 'ruff')\n",
    ],
    ids=["unquoted", "quoted", "spec-lookup"],
)
def test_the_child_missing_module_is_missing_tool_not_a_parse_error(
    stderr, stdout, returncode
):
    """The parent availability gate can be satisfied by a repo-shipped
    ``ruff.py`` the ``-P`` child cannot import (the scanned tree is off its
    ``sys.path``). The interpreter's own message means the tool was absent for
    this run; it wins over a partial stdout payload and over the exit code, so
    moving the check back inside the empty-stdout or post-exit-code branch
    would read this as a parse or execution error."""
    report = _decode(
        subprocess.CompletedProcess(
            args=[], returncode=returncode, stdout=stdout, stderr=stderr
        )
    )

    assert report.status == "missing_tool"
    assert report.diagnostics is None


def test_a_different_missing_module_stays_a_parse_error():
    """Only the ruff module is the absent tool; a ruff whose own import failed
    is still a report ruff did not produce."""
    report = _decode(
        subprocess.CompletedProcess(
            args=[],
            returncode=1,
            stdout="",
            stderr=f"{sys.executable}: No module named ruff_something\n",
        )
    )

    assert report.status == "parse_error"
    assert report.diagnostics is None


@pytest.mark.parametrize(
    ("exc", "returncode", "stdout", "status", "reason", "confidence", "remediation"),
    _REFUSALS,
)
def test_every_refusal_maps_to_one_reduced_smells_record(
    tmp_path, exc, returncode, stdout, status, reason, confidence, remediation
):
    """The real ``ruff_cli`` classifier must drive the mapping: a mapper that
    treated a missing tool like a timeout, or returned ``None`` for a refusal,
    fails here. The summary must keep the custom detectors' work visible."""
    with _ruff_module_present(), _patch_ruff_run(exc, returncode, stdout):
        result = _run_seam(tmp_path)

    assert result.report.status == status
    assert result.entries is None

    record = result.coverage()

    assert record is not None
    assert record.detector == "smells"
    assert record.status == "reduced"
    assert record.reason == reason
    assert record.confidence == confidence
    assert record.tool == "ruff"
    assert "custom smell detectors still ran" in record.summary
    assert remediation in record.remediation
    assert "ruff" in record.impact.lower()


def test_a_completed_run_records_no_gap_for_clean_or_finding(tmp_path):
    """Both completed shapes are full coverage. Mapping "ran with findings" or
    "ran clean" to a reduced record would warn on every healthy scan."""
    diagnostic = _ruff_diagnostic(tmp_path)

    with _ruff_module_present(), patch(
        _RUN_BOUNDED,
        return_value=_completed(returncode=1, stdout=json.dumps([diagnostic])),
    ):
        finding = _run_seam(tmp_path)

    assert finding.report.status == "ran"
    assert finding.coverage() is None
    assert [entry["id"] for entry in finding.entries] == ["bare_except"]

    with _ruff_module_present(), patch(
        _RUN_BOUNDED, return_value=_completed(stdout="[]")
    ):
        clean = _run_seam(tmp_path)

    assert clean.report.status == "ran"
    assert clean.entries == []
    assert clean.coverage() is None


@pytest.mark.parametrize(
    ("exc", "returncode", "stdout", "status", "reason", "confidence", "remediation"),
    _REFUSALS,
)
def test_tolerant_api_still_returns_none_for_every_refusal(
    tmp_path, exc, returncode, stdout, status, reason, confidence, remediation
):
    """Current callers and tests depend on ``None`` meaning "did not report";
    returning ``[]`` for a refusal would reintroduce the original bug."""
    with _patch_ruff_run(exc, returncode, stdout):
        assert detect_with_ruff_smells(tmp_path) is None


def test_tolerant_api_keeps_its_none_empty_and_entries_contract(tmp_path):
    with patch(_RUN_BOUNDED, return_value=_completed(stdout="[]")):
        assert detect_with_ruff_smells(tmp_path) == []

    diagnostic = _ruff_diagnostic(tmp_path)
    with patch(
        _RUN_BOUNDED,
        return_value=_completed(returncode=1, stdout=json.dumps([diagnostic])),
    ):
        entries = detect_with_ruff_smells(tmp_path)

    assert [entry["id"] for entry in entries] == ["bare_except"]
    assert entries[0]["matches"] == [{"file": str(tmp_path / "legacy.py"), "line": 7}]


def test_tolerant_api_still_launches_when_the_ruff_module_is_missing(tmp_path):
    """The tolerant function keeps its old unconditional launch: callers and
    tests that fake the subprocess must not depend on the host's install. Only
    the status seam checks availability."""
    with patch.object(importlib.util, "find_spec", return_value=None), patch(
        _RUN_BOUNDED, return_value=_completed(stdout="[]")
    ) as run:
        assert detect_with_ruff_smells(tmp_path) == []

    assert run.call_count == 1


@pytest.mark.parametrize(
    ("exc", "returncode", "stdout", "status", "reason", "confidence", "remediation"),
    _REFUSALS,
)
def test_ruff_refusal_records_one_matching_gap_and_keeps_custom_work(
    tmp_path, exc, returncode, stdout, status, reason, confidence, remediation
):
    """A refusal must not drop the custom smell findings or their potential,
    and the two coverage channels must carry the same single record. The
    persisted scan coverage is checked too: ``detectors`` and ``warnings``
    have to read back identically."""
    lang = _lang()

    with (
        patch(_DETECT_SMELLS, return_value=(_custom_entries(tmp_path), 7)),
        _ruff_module_present(),
        _patch_ruff_run(exc, returncode, stdout),
    ):
        issues, potentials = phase_smells(tmp_path, lang)

    assert [issue["detail"]["smell_id"] for issue in issues] == ["long_function"]
    assert potentials == {"smells": 7}

    record = lang.detector_coverage["smells"]
    assert record["detector"] == "smells"
    assert record["status"] == "reduced"
    assert record["reason"] == reason
    assert record["confidence"] == confidence
    assert "custom smell detectors still ran" in record["summary"]
    assert remediation in record["remediation"]

    assert lang.coverage_warnings == [record]

    state: dict = {}
    persist_scan_coverage(state, lang)
    coverage = state["scan_coverage"]["python"]
    assert coverage["status"] == "reduced"
    assert coverage["detectors"]["smells"] == record
    assert coverage["warnings"] == [record]


def test_phase_records_the_module_gate_as_missing_dependency(tmp_path):
    """The default-install path: the gate reports the absent module without a
    launch, and the phase still keeps the custom finding and potential."""
    lang = _lang()

    with (
        patch(_DETECT_SMELLS, return_value=(_custom_entries(tmp_path), 7)),
        patch.object(importlib.util, "find_spec", return_value=None),
        patch(_RUN_BOUNDED) as run,
    ):
        issues, potentials = phase_smells(tmp_path, lang)

    assert run.call_count == 0
    assert [issue["detail"]["smell_id"] for issue in issues] == ["long_function"]
    assert potentials == {"smells": 7}

    record = lang.detector_coverage["smells"]
    assert record["status"] == "reduced"
    assert record["reason"] == "missing_dependency"
    assert record["confidence"] == 0.6
    assert "pip install ruff" in record["remediation"]
    assert lang.coverage_warnings == [record]


def test_repeated_refusals_keep_one_matching_warning(tmp_path):
    """Appending on every phase call would duplicate the gap; the shared
    recorder has to replace the warning for a detector it already published."""
    lang = _lang()

    with (
        patch(_DETECT_SMELLS, return_value=([], 0)),
        _ruff_module_present(),
        patch(_RUN_CHECK, return_value=RuffReport("missing_tool", detail="ruff")),
    ):
        phase_smells(tmp_path, lang)
        phase_smells(tmp_path, lang)

    assert len(lang.coverage_warnings) == 1
    assert lang.coverage_warnings == [lang.detector_coverage["smells"]]


def test_completed_clean_run_keeps_custom_work_and_records_no_gap(tmp_path):
    """A real ruff report must be merged without inventing coverage, and the
    phase must still run ruff exactly once."""
    lang = _lang()
    custom = _custom_entries(tmp_path)

    with (
        patch(_DETECT_SMELLS, return_value=(custom, 7)),
        _ruff_module_present(),
        patch(_RUN_BOUNDED, return_value=_completed(stdout="[]")) as run,
    ):
        issues, potentials = phase_smells(tmp_path, lang)

    assert run.call_count == 1
    assert [issue["detail"]["smell_id"] for issue in issues] == ["long_function"]
    assert potentials == {"smells": 7}
    assert lang.detector_coverage == {}
    assert lang.coverage_warnings == []


def test_completed_finding_run_merges_ruff_entries_and_records_no_gap(tmp_path):
    lang = _lang()
    custom = _custom_entries(tmp_path)

    with (
        patch(_DETECT_SMELLS, return_value=(custom, 7)),
        _ruff_module_present(),
        patch(
            _RUN_BOUNDED,
            return_value=_completed(
                returncode=1,
                stdout=json.dumps([_ruff_diagnostic(tmp_path)]),
            ),
        ),
    ):
        issues, potentials = phase_smells(tmp_path, lang)

    assert [issue["detail"]["smell_id"] for issue in issues] == [
        "long_function",
        "bare_except",
    ]
    assert potentials == {"smells": 7}
    assert lang.detector_coverage == {}
    assert lang.coverage_warnings == []


def _untrusted():
    return RuntimeContext(
        untrusted_project=True, allowed_tool_capabilities=frozenset()
    )


def test_consent_refusal_is_distinct_and_names_the_flag(tmp_path):
    """An untrusted-mode refusal must not read as a broken ruff install: the
    report carries the shared refusal token, nothing launches, and the
    remediation is the refusal detail naming --allow-tool-execution."""
    with (
        runtime_scope(_untrusted()),
        _ruff_module_present(),
        patch(_RUN_BOUNDED) as run,
    ):
        result = _run_seam(tmp_path)

    assert run.call_count == 0
    assert result.report.status == "tool_execution_refused"
    assert result.entries is None

    record = result.coverage()

    assert record is not None
    assert record.detector == "smells"
    assert record.status == "reduced"
    assert record.reason == "tool_execution_refused"
    assert record.confidence == 0.6
    assert "--allow-tool-execution executes_project_tool" in record.remediation
    assert "pip install" not in record.remediation
    assert "Verify `ruff check` runs manually" not in record.remediation
    assert "custom smell detectors still ran" in record.summary


def test_phase_records_consent_refusal_and_keeps_custom_work(tmp_path):
    lang = _lang()

    with (
        runtime_scope(_untrusted()),
        patch(_DETECT_SMELLS, return_value=(_custom_entries(tmp_path), 7)),
        _ruff_module_present(),
        patch(_RUN_BOUNDED) as run,
    ):
        issues, potentials = phase_smells(tmp_path, lang)

    assert run.call_count == 0
    assert [issue["detail"]["smell_id"] for issue in issues] == ["long_function"]
    assert potentials == {"smells": 7}

    record = lang.detector_coverage["smells"]
    assert record["status"] == "reduced"
    assert record["reason"] == "tool_execution_refused"
    assert record["confidence"] == 0.6
    assert "--allow-tool-execution executes_project_tool" in record["remediation"]
    assert "pip install" not in record["remediation"]
    assert lang.coverage_warnings == [record]


@pytest.mark.parametrize(
    "truncated_kwargs",
    [
        {"output_truncated": True},
        {"stderr_truncated": True},
    ],
    ids=["stdout-truncated", "stderr-truncated"],
)
def test_truncated_ruff_capture_is_incomplete_not_clean(
    tmp_path, truncated_kwargs
):
    """A clean-looking ``[]`` cut at the runner cap is not a completed run:
    the prefix must never parse as a clean report."""
    completed = BoundedCompletedProcess(
        ["ruff"], 0, "[]", "", **truncated_kwargs
    )

    with _ruff_module_present(), patch(_RUN_BOUNDED, return_value=completed):
        result = _run_seam(tmp_path)

    assert result.report.status == "parse_error"
    assert result.report.diagnostics is None
    assert result.entries is None

    record = result.coverage()

    assert record is not None
    assert record.status == "reduced"
    assert record.reason == "parse_error"
    assert "truncated" in record.summary
