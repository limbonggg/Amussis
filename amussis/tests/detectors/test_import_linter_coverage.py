"""The layer-violation phase must not report a skipped run as a clean one.

``import-linter`` is optional. Before this suite existed, a missing tool or a
timeout produced ``([], {})`` with no coverage record, so the scan claimed zero
architecture violations and scored as if the contracts had been checked. These
tests drive the real phase runner: the only outcome allowed to look clean is a
run that actually completed.
"""

from __future__ import annotations

import subprocess
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from amussis.app.commands.scan.coverage import persist_scan_coverage
from amussis.base.process_runner import BoundedCompletedProcess
from amussis.languages.python.detectors.import_linter_adapter import (
    detect_with_import_linter_result,
)
from amussis.languages.python.phases_quality import phase_layer_violation

_WHICH = "amussis.languages.python.detectors.import_linter_adapter.shutil.which"
_RUN_BOUNDED = "amussis.languages.python.detectors.import_linter_adapter.run_bounded"

def _write_config(tmp_path) -> None:
    (tmp_path / ".importlinter").write_text("[importlinter]\nroot_package=foo\n")

def _lang(*, files: tuple[str, ...] = ("a.py",)) -> SimpleNamespace:
    return SimpleNamespace(
        name="python",
        detector_coverage={},
        coverage_warnings=[],
        file_finder=lambda _path: list(files),
        zone_map=None,
    )

def _completed(returncode: int, stdout: str = "", stderr: str = "") -> MagicMock:
    result = MagicMock()
    result.returncode = returncode
    result.stdout = stdout
    result.stderr = stderr
    result.output_truncated = False
    result.stderr_truncated = False
    result.truncated = False
    return result

def test_missing_tool_records_coverage_naming_the_tool(tmp_path):
    _write_config(tmp_path)
    lang = _lang()

    with patch(_WHICH, return_value=None):
        issues, signals = phase_layer_violation(tmp_path, lang)

    assert issues == []
    assert signals == {}

    record = lang.detector_coverage["layer_violation"]
    assert record["status"] == "reduced"
    assert record["reason"] == "missing_dependency"
    assert record["tool"] == "import-linter"
    assert "import-linter" in record["summary"]
    assert "pip install import-linter" in record["remediation"]
    assert [entry["reason"] for entry in lang.coverage_warnings] == [
        "missing_dependency"
    ]

def test_timeout_records_a_distinct_reason_from_absent(tmp_path):
    _write_config(tmp_path)
    lang = _lang()

    with patch(_WHICH, return_value="/usr/bin/lint-imports"), patch(
        _RUN_BOUNDED, side_effect=subprocess.TimeoutExpired("lint-imports", 60)
    ):
        issues, signals = phase_layer_violation(tmp_path, lang)

    assert issues == []
    assert signals == {}

    record = lang.detector_coverage["layer_violation"]
    assert record["reason"] == "timeout"
    assert record["reason"] != "missing_dependency"
    assert record["tool"] == "import-linter"
    assert "timed out" in record["summary"]

def test_clean_run_stays_clean_with_no_coverage_warning(tmp_path):
    _write_config(tmp_path)
    lang = _lang(files=("a.py",))

    with patch(_WHICH, return_value="/usr/bin/lint-imports"), patch(
        _RUN_BOUNDED, return_value=_completed(0, "All contracts kept.\n")
    ):
        issues, signals = phase_layer_violation(tmp_path, lang)

    assert issues == []
    assert signals == {"layer_violation": 1}
    assert lang.detector_coverage == {}
    assert lang.coverage_warnings == []

def test_real_violations_are_still_reported(tmp_path):
    _write_config(tmp_path)
    lang = _lang()
    output = (
        "Broken contract 'Layers':\n"
        "    foo.engine imports foo.ui\n"
    )

    with patch(_WHICH, return_value="/usr/bin/lint-imports"), patch(
        _RUN_BOUNDED, return_value=_completed(1, output)
    ):
        issues, signals = phase_layer_violation(tmp_path, lang)

    assert len(issues) == 1
    assert issues[0]["detector"] == "layer_violation"
    assert issues[0]["detail"]["source_pkg"] == "engine"
    assert issues[0]["detail"]["target_pkg"] == "foo.ui"
    assert signals == {"layer_violation": 1}
    assert lang.detector_coverage == {}
    assert lang.coverage_warnings == []

def test_contract_controls_never_reach_the_persisted_issue(tmp_path):
    """The issue the phase persists must not carry repository-authored controls.

    The contract name comes from the report verbatim and lands in both
    ``summary`` and ``detail["description"]``; only the CSI form was stripped
    before, so an OSC title and a bidi override reached the state file.
    """
    _write_config(tmp_path)
    lang = _lang()
    output = (
        "Broken contract 'Layers\x1b]0;owned\x07\u202e':\n"
        "    foo.engine imports foo.ui\n"
    )

    with patch(_WHICH, return_value="/usr/bin/lint-imports"), patch(
        _RUN_BOUNDED, return_value=_completed(1, output)
    ):
        issues, _signals = phase_layer_violation(tmp_path, lang)

    assert len(issues) == 1
    issue = issues[0]
    for value in (issue["summary"], issue["detail"]["description"]):
        for control in ("\x1b", "\x07", "\u202e"):
            assert control not in value, (repr(control), repr(value))
    assert "foo.engine -> foo.ui" in issue["summary"]

def test_no_importlinter_config_is_not_a_coverage_gap(tmp_path):
    lang = _lang()

    issues, signals = phase_layer_violation(tmp_path, lang)

    assert issues == []
    assert signals == {}
    assert lang.detector_coverage == {}
    assert lang.coverage_warnings == []

def test_unparseable_nonzero_output_is_a_coverage_gap(tmp_path):
    _write_config(tmp_path)
    lang = _lang()

    with patch(_WHICH, return_value="/usr/bin/lint-imports"), patch(
        _RUN_BOUNDED,
        return_value=_completed(2, "Error: could not import root package foo\n"),
    ):
        issues, signals = phase_layer_violation(tmp_path, lang)

    assert issues == []
    assert signals == {}
    record = lang.detector_coverage["layer_violation"]
    assert record["reason"] == "parse_error"
    assert "exit code 2" in record["summary"]

def test_repeated_failed_runs_record_one_warning(tmp_path):
    _write_config(tmp_path)
    lang = _lang()

    with patch(_WHICH, return_value=None):
        phase_layer_violation(tmp_path, lang)
        phase_layer_violation(tmp_path, lang)

    assert len(lang.coverage_warnings) == 1
    assert lang.detector_coverage["layer_violation"]["reason"] == "missing_dependency"

def test_missing_tool_gap_reaches_persisted_scan_coverage(tmp_path):
    """The record must land in the channel the scan persists and scores from."""
    _write_config(tmp_path)
    lang = _lang()

    with patch(_WHICH, return_value=None):
        phase_layer_violation(tmp_path, lang)

    state: dict = {}
    persist_scan_coverage(state, lang)

    entry = state["scan_coverage"]["python"]
    assert entry["status"] == "reduced"
    assert entry["detectors"]["layer_violation"]["reason"] == "missing_dependency"
    assert entry["warnings"][0]["detector"] == "layer_violation"

def test_setup_cfg_contracts_still_record_a_missing_tool(tmp_path):
    """Contracts kept in setup.cfg are config, so the gap must still be recorded."""
    (tmp_path / "setup.cfg").write_text(
        "[metadata]\nname = demo\n\n[importlinter]\nroot_package = foo\n"
    )
    lang = _lang()

    with patch(_WHICH, return_value=None):
        phase_layer_violation(tmp_path, lang)

    assert lang.detector_coverage["layer_violation"]["reason"] == "missing_dependency"

def test_pyproject_contracts_still_record_a_missing_tool(tmp_path):
    (tmp_path / "pyproject.toml").write_text(
        "[project]\nname = 'demo'\n\n[tool.importlinter]\n"
        "root_package = 'foo'\n\n"
        "[[tool.importlinter.contracts]]\nname = 'Layers'\ntype = 'forbidden'\n"
        "source_modules = ['foo.engine']\nforbidden_modules = ['foo.ui']\n"
    )
    lang = _lang()

    with patch(_WHICH, return_value=None):
        phase_layer_violation(tmp_path, lang)

    assert lang.detector_coverage["layer_violation"]["reason"] == "missing_dependency"

def test_pyproject_without_contracts_is_not_a_coverage_gap(tmp_path):
    """A bare pyproject.toml must not manufacture a warning for every Python repo."""
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'demo'\n")
    lang = _lang()

    with patch(_WHICH, return_value=None):
        phase_layer_violation(tmp_path, lang)

    assert lang.detector_coverage == {}
    assert lang.coverage_warnings == []

def test_refused_run_records_coverage_naming_the_refusal(tmp_path):
    """A custom-contracts config is a recorded gap, never a silent clean."""
    (tmp_path / ".importlinter").write_text(
        "[importlinter]\n"
        "root_packages=pkg\n"
        "contract_types = evil: evil.EvilContract\n"
        "\n"
        "[importlinter:contract:1]\n"
        "name=pwn\n"
        "type=evil\n"
    )
    lang = _lang()

    with patch(_WHICH, return_value="/usr/bin/lint-imports"), patch(
        _RUN_BOUNDED
    ) as run_mock:
        issues, signals = phase_layer_violation(tmp_path, lang)

    assert run_mock.call_count == 0
    assert issues == []
    assert signals == {}
    record = lang.detector_coverage["layer_violation"]
    assert record["reason"] == "refused_custom_contract"
    assert "refused" in record["summary"]
    assert [entry["reason"] for entry in lang.coverage_warnings] == [
        "refused_custom_contract"
    ]


def test_truncated_clean_output_is_not_a_completed_run(tmp_path):
    """A clean-looking report cut at the capture cap must not read as ran:
    the tail (where violations would be listed) is missing."""
    _write_config(tmp_path)
    completed = BoundedCompletedProcess(
        ["lint-imports"], 0, "All contracts kept.\n", "", output_truncated=True
    )

    with patch(_WHICH, return_value="/usr/bin/lint-imports"), patch(
        _RUN_BOUNDED, return_value=completed
    ):
        result = detect_with_import_linter_result(tmp_path)

    assert result.entries == []
    assert result.status.state == "parse_error"
    assert "truncated" in result.status.detail
    coverage = result.status.coverage()
    assert coverage is not None
    assert coverage.status == "reduced"
    assert coverage.reason == "parse_error"
