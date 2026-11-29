"""End-to-end CLI regression: reduced detector coverage cannot prove absence.

Two Python scans run through the real ``amussis.cli`` entry point against a
fresh tmp project with a real ``.amussis`` state and query payload. Only the
external-linter seams are stubbed inside the child process: unused-linter
availability, the supplemental ruff-smells status, and the optional bandit
run. Everything else -- phase wiring, coverage recording, the merge guard,
state persistence and the query payload -- is production code.

What each test defends:

* ``test_scan_without_unused_linter_records_gap_and_keeps_open_findings``
  kills the pre-fix behaviour where ``phase_unused`` used the tolerant
  ``detect_unused`` wrapper, published the discovered-file count as the
  ``unused`` denominator, recorded no gap, and let merge absence inference
  auto-resolve an existing unused finding.

* ``test_scan_with_ruff_smells_refused_keeps_custom_potential_and_open_findings``
  kills the pre-fix behaviour where ``phase_smells`` read a ruff refusal as
  "no findings": the fourteen ruff-only rule families vanished with no
  coverage record, and a custom smell finding could corroborate the absence
  of an old ruff-only finding.

The oracle is the persisted state and ``query.json`` the real CLI writes --
the coverage record the merge guard reads, the potentials it publishes, and
the status of the seeded findings -- checked against the contract stated in
each test's docstring, not a reimplementation of the phases.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.engine._state.filtering import make_issue
from amussis.engine._state.merge import MergeScanOptions, merge_scan
from amussis.engine._state.persistence import load_state, save_state
from amussis.engine._state.schema import empty_state

#: Repository root, prepended to ``PYTHONPATH`` so the child imports this
#: checkout rather than whatever ``amussis`` happens to be installed.
REPO_ROOT = Path(__file__).resolve().parents[4]

#: Set inside the child so one bridge script can model either outage.
SCENARIO_ENV = "AMUSSIS_TEST_DETECTOR_OUTAGE"

#: Fixture path and the two prior findings seeded into the state.
_FIXTURE_FILE = "src/app.py"
_UNUSED_NAME = "math:2"
_ROUGH_SMELL_NAME = "bare_except"


_BRIDGE = textwrap.dedent(
    r'''
    """Run one real CLI scan with the external-linter seams pinned.

    This script is executed by ``python -c`` inside the fixture project. It
    patches only detector seams, never the scan command, the coverage
    recorder, the merge or the state writer.
    """

    import os
    import sys
    from pathlib import Path

    from amussis.cli import main as cli_main
    from amussis.languages.python import _security, phases_quality
    from amussis.languages.python.detectors import unused
    from amussis.languages.python.detectors.bandit_adapter import (
        BanditRunStatus,
        BanditScanResult,
    )
    from amussis.languages.python.detectors.ruff_cli import RuffReport

    try:
        from amussis.languages.python.detectors.ruff_smells import RuffSmellsResult
    except ImportError:
        # The pre-fix module has no typed result. The bridge must still reach
        # the scan and the merge to expose what the old behaviour did, so model
        # a completed run instead of dying on the import.
        class RuffSmellsResult:
            def __init__(self, entries, report):
                self.entries = entries
                self.report = report

            def coverage(self):
                return None

    SCENARIO = os.environ["AMUSSIS_TEST_DETECTOR_OUTAGE"]


    def _python_file_count(path):
        return len(list(Path(path).rglob("*.py")))


    def _unused_baseline_clean(path, category="all"):
        return [], _python_file_count(path)


    def _ruff_baseline_clean(_path):
        return []


    def _unused_clean(path, category="all"):
        return [], _python_file_count(path), None


    def _unused_refused(path, category="all"):
        return (
            [],
            _python_file_count(path),
            "neither ruff nor pyflakes could run, so unused symbols were "
            "never checked (install ruff or pyflakes)",
        )


    def _ruff_ran(_path):
        # A completed clean run: coverage is full, so no gap is recorded.
        return RuffSmellsResult(
            entries=[], report=RuffReport("ran", diagnostics=[])
        )


    def _ruff_missing(_path):
        return RuffSmellsResult(
            entries=None,
            report=RuffReport(
                "missing_tool", detail="ruff module is not importable"
            ),
        )


    def _bandit_skipped(_files, _zone_map, **_kwargs):
        # Bandit is an optional third-party linter; stub its execution seam so
        # the test neither depends on the host's extras nor launches a tool.
        return BanditScanResult(
            entries=[],
            files_scanned=0,
            status=BanditRunStatus(state="missing_tool"),
        )


    # The pre-fix phases call these tolerant wrappers, which must not launch a
    # real linter on a host that happens to have one. Silent clean stubs let a
    # baseline scan publish the fake potential and reach the merge, so the test
    # fails on the behaviour it asserts -- no gap, a published denominator, a
    # resolved finding -- rather than crashing inside a phase.
    unused.detect_unused = _unused_baseline_clean
    phases_quality.detect_with_ruff_smells = _ruff_baseline_clean
    _security.detect_with_bandit_files = _bandit_skipped

    if SCENARIO == "unused_refused":
        unused.detect_unused_checked = _unused_refused
        phases_quality.detect_with_ruff_smells_status = _ruff_ran
    elif SCENARIO == "ruff_refused":
        unused.detect_unused_checked = _unused_clean
        phases_quality.detect_with_ruff_smells_status = _ruff_missing
    else:
        raise SystemExit(f"unknown scenario: {SCENARIO}")

    sys.argv = [
        "amussis",
        "scan",
        "--lang",
        "python",
        "--path",
        ".",
        "--state",
        ".amussis/state.json",
        "--skip-slow",
        "--no-badge",
    ]
    cli_main()
    '''
)


def _fixture_project(tmp_path: Path) -> Path:
    """A one-file Python project with a real TODO smell and an unused import."""
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    (project / "src" / "app.py").write_text(
        '"""Small fixture module."""\n'
        "import math\n"
        "\n"
        "# TODO: replace the placeholder arithmetic with the real formula.\n"
        "def compute(value):\n"
        "    return value + 1\n",
        encoding="utf-8",
    )
    (project / "pyproject.toml").write_text(
        '[project]\nname = "refusal-fixture"\nversion = "0.0.0"\n',
        encoding="utf-8",
    )
    return project


def _seed_prior_scan(
    project: Path,
    state_path: Path,
    *,
    detector: str,
    name: str,
    tier: int,
    confidence: str,
    summary: str,
    detail: dict,
) -> str:
    """Save one open finding through the real merge/state helpers.

    A prior completed scan is the state the acceptance calls "seeded": the
    finding must be open, in scope, and backed by a file that still exists, so
    the only reason a later scan may resolve it is detector absence.
    """
    with runtime_scope(RuntimeContext(project_root=project)):
        prior = make_issue(
            detector,
            _FIXTURE_FILE,
            name,
            tier=tier,
            confidence=confidence,
            summary=summary,
            detail=detail,
        )
    state = empty_state()
    merge_scan(
        state,
        [prior],
        MergeScanOptions(
            lang="python",
            scan_path=".",
            potentials={"unused": 1, "smells": 1},
        ),
    )
    save_state(state, state_path)
    return prior["id"]


def _run_scan(
    project: Path, tmp_path: Path, scenario: str
) -> subprocess.CompletedProcess[str]:
    """Run the real CLI in a child process rooted entirely inside *tmp_path*."""
    env = dict(os.environ)
    for key in (
        "AMUSSIS_ROOT",
        "AMUSSIS_OPERATOR_CONFIG",
        "AMUSSIS_TRUST_PLUGINS",
        "AMUSSIS_LOG_LEVEL",
        SCENARIO_ENV,
    ):
        env.pop(key, None)
    env["AMUSSIS_ROOT"] = str(project)
    env["AMUSSIS_OPERATOR_CONFIG"] = str(tmp_path / "operator-config.json")
    python_path = [str(REPO_ROOT)]
    if env.get("PYTHONPATH"):
        python_path.append(env["PYTHONPATH"])
    env["PYTHONPATH"] = os.pathsep.join(python_path)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["NO_COLOR"] = "1"
    env[SCENARIO_ENV] = scenario
    return subprocess.run(  # noqa: S603 - fixed interpreter, no shell
        [sys.executable, "-B", "-c", _BRIDGE],
        cwd=project,
        env=env,
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=120,
        check=False,
    )


def _query_payload(project: Path) -> dict:
    query_file = project / ".amussis" / "query.json"
    return json.loads(query_file.read_text(encoding="utf-8"))


def _reduced_channels(payload: dict, detector: str) -> dict:
    """Assert the two persisted coverage channels carry one agreed record.

    ``scan_coverage.<lang>.detectors`` is the coverage channel the merge guard
    reads and ``.warnings`` is the user-facing list. Both must name the same
    gap with the same status/confidence/reason; a record in one channel and
    not the other is exactly the drift this test exists to catch.
    """
    coverage = payload["scan_coverage"]["python"]
    detectors = coverage["detectors"]
    warnings = coverage["warnings"]
    assert detector in detectors, coverage
    record = detectors[detector]
    matching = [
        entry for entry in warnings if entry.get("detector") == detector
    ]
    assert len(matching) == 1, warnings
    assert matching[0] == record
    return record


def test_scan_without_unused_linter_records_gap_and_keeps_open_findings(
    tmp_path: Path,
) -> None:
    """A refused unused run is a gap, publishes no potential, resolves nothing.

    Kills: publishing the discovered-file count as the ``unused`` denominator
    while recording no coverage; and merge absence inference auto-resolving an
    open unused finding the refused scan never checked.
    """
    project = _fixture_project(tmp_path)
    state_path = project / ".amussis" / "state.json"
    issue_id = _seed_prior_scan(
        project,
        state_path,
        detector="unused",
        name=_UNUSED_NAME,
        tier=1,
        confidence="high",
        summary="Unused import: math",
        detail={"line": 2, "category": "imports"},
    )

    result = _run_scan(project, tmp_path, "unused_refused")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Coverage reduced (unused)" in result.stdout
    payload = _query_payload(project)

    record = _reduced_channels(payload, "unused")
    assert record["status"] == "reduced"
    assert record["confidence"] == 0.0
    assert record["reason"] == "detector_unavailable"
    assert record["tool"] == "ruff/pyflakes"
    remediation = record["remediation"]
    assert "pip install ruff" in remediation
    assert "pip install pyflakes" in remediation
    assert "ruff check" in remediation

    # No denominator for a detector that never ran -- but the rest of the scan
    # still published its potentials, so the assertion is about `unused` only.
    potentials = payload["potentials"]["python"]
    assert "unused" not in potentials
    assert potentials["smells"] == 1

    # The refused scan resolved nothing: the seeded finding stays open.
    assert payload["diff"]["auto_resolved"] == 0
    issue = load_state(state_path)["work_items"][issue_id]
    assert issue["status"] == "open"
    assert issue.get("resolved_at") is None
    assert issue.get("resolution_kind") is None


def test_scan_with_ruff_smells_refused_keeps_custom_potential_and_open_findings(
    tmp_path: Path,
) -> None:
    """A ruff smells refusal keeps the custom detector's work and its findings.

    Kills: reading ``detect_with_ruff_smells(...) is None`` as "no findings",
    which dropped the ruff-only rule families without a coverage record; and a
    current custom smell finding corroborating the absence of an old
    ruff-only finding.
    """
    project = _fixture_project(tmp_path)
    state_path = project / ".amussis" / "state.json"
    issue_id = _seed_prior_scan(
        project,
        state_path,
        detector="smells",
        name=_ROUGH_SMELL_NAME,
        tier=1,
        confidence="high",
        summary="1x Bare except clause",
        detail={
            "smell_id": "bare_except",
            "severity": "high",
            "count": 1,
            "lines": [5],
        },
    )

    result = _run_scan(project, tmp_path, "ruff_refused")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Coverage reduced (smells)" in result.stdout
    payload = _query_payload(project)

    record = _reduced_channels(payload, "smells")
    assert record["status"] == "reduced"
    assert record["confidence"] == 0.6
    assert record["reason"] == "missing_dependency"
    assert record["tool"] == "ruff"
    assert "pip install ruff" in record["remediation"]

    # The custom smell detectors ran, so their denominator survives the gap.
    potentials = payload["potentials"]["python"]
    assert potentials["smells"] == 1

    # Control: a completed unused run records no gap and keeps its potential.
    coverage = payload["scan_coverage"]["python"]
    unused_record = coverage["detectors"].get("unused")
    assert unused_record is None or unused_record["status"] == "full"
    assert potentials["unused"] == 1
    assert not [
        entry
        for entry in coverage["warnings"]
        if entry.get("detector") == "unused"
    ]

    # The custom finding is current; the absent ruff-only one still stays open.
    assert payload["diff"]["auto_resolved"] == 0
    work_items = load_state(state_path)["work_items"]
    assert work_items[issue_id]["status"] == "open"
    assert work_items[issue_id].get("resolved_at") is None
    custom_id = "smells::src/app.py::todo_fixme"
    assert work_items[custom_id]["status"] == "open"
