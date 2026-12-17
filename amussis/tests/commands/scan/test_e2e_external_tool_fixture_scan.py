"""End-to-end external adapter fixtures through real plugin wiring and CLI.

Each case installs a fake executable in a temporary bin directory prepended to
the child PATH, materializes a matching source tree, and drives the real CLI
subprocesses.  The finding scan must produce the fixture work items with full
detector coverage; status and check must see the same strict score and finding,
and check must gate it.  A clean empty-output control passes, while malformed
output reduces detector coverage with a parser error and blocks check.
"""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from amussis.tests._cli_harness import (
    loads_single_json,
    read_json,
    run_cli,
    state_file,
    write_tree,
)

_FIXTURE_DIR = Path(__file__).resolve().parents[2] / "fixtures" / "external_tools"
_TARGET_STRICT_SCORE = 95
_MALFORMED_OUTPUT = "not json"


@dataclass(frozen=True)
class _AdapterCase:
    lang: str
    tool: str
    detector: str
    fixture: str
    finding_exit_code: int
    empty_output: str
    files: tuple[tuple[str, str], ...]
    expected: tuple[tuple[str, int, str], ...]


_ADAPTER_CASES = (
    pytest.param(
        _AdapterCase(
            lang="haskell",
            tool="hlint",
            detector="hlint_suggestion",
            fixture="hlint.json",
            finding_exit_code=0,
            empty_output="[]",
            files=(
                ("src/Main.hs", 'module Main where\nmain = putStrLn "hi"'),
                ("src/Nested/Util.hs", "module Nested.Util where"),
            ),
            expected=(
                ("src/Main.hs", 14, "Use infix"),
                ("src/Nested/Util.hs", 3, "Redundant bracket"),
            ),
        ),
        id="hlint",
    ),
    pytest.param(
        _AdapterCase(
            lang="bash",
            tool="shellcheck",
            detector="shellcheck_warning",
            fixture="shellcheck.json",
            finding_exit_code=1,
            empty_output='{"comments": []}',
            files=(
                ("scripts/deploy/run.sh", '#!/bin/sh\necho "$var"'),
                ("scripts/check.sh", "#!/bin/sh\necho hi"),
            ),
            expected=(
                (
                    "scripts/deploy/run.sh",
                    5,
                    "Double quote to prevent globbing and word splitting.",
                ),
                (
                    "scripts/check.sh",
                    1,
                    "Tips depend on target shell and yours is unknown.",
                ),
            ),
        ),
        id="shellcheck",
    ),
    pytest.param(
        _AdapterCase(
            lang="clojure",
            tool="clj-kondo",
            detector="clj_kondo_issue",
            fixture="clj_kondo.json",
            finding_exit_code=2,
            empty_output='{"findings": []}',
            files=(
                ("src/app/core.clj", "(ns app.core)"),
                ("src/app/other.cljc", "(ns app.other)"),
            ),
            expected=(
                (
                    "src/app/core.clj",
                    12,
                    "unused binding: unused-value",
                ),
                ("src/app/core.clj", 0, "Found syntax error"),
                ("src/app/other.cljc", 0, "shadowed binding: x"),
            ),
        ),
        id="clj-kondo",
    ),
    pytest.param(
        _AdapterCase(
            lang="powershell",
            tool="pwsh",
            detector="psscriptanalyzer_warning",
            fixture="psscriptanalyzer.json",
            finding_exit_code=0,
            empty_output="[]",
            files=(
                ("scripts/deploy/Send-Report.ps1", '$ReportPath = "x"'),
            ),
            expected=(
                (
                    "scripts/deploy/Send-Report.ps1",
                    3,
                    "The variable 'ReportPath' is assigned but never used.",
                ),
            ),
        ),
        id="psscriptanalyzer",
    ),
)


def _fixture_output(case: _AdapterCase, root: Path) -> str:
    text = (_FIXTURE_DIR / case.fixture).read_text(encoding="utf-8")
    if "/workspace/demo" not in text:
        return text

    def _rewrite(value: object) -> object:
        if isinstance(value, str):
            return value.replace("/workspace/demo", str(root.resolve()))
        if isinstance(value, list):
            return [_rewrite(item) for item in value]
        if isinstance(value, dict):
            return {key: _rewrite(item) for key, item in value.items()}
        return value

    return json.dumps(_rewrite(json.loads(text)))


def _install_fake_tool(
    bin_dir: Path,
    tool: str,
    output: str,
    exit_code: int,
) -> dict[str, str]:
    bin_dir.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        payload_file = bin_dir / f"{tool}.payload"
        payload_file.write_text(output, encoding="utf-8")
        script = (
            "@echo off\r\n"
            f'type "%~dp0{tool}.payload"\r\n'
            f"exit /b {exit_code}\r\n"
        )
        (bin_dir / f"{tool}.cmd").write_text(script, encoding="utf-8")
    else:
        delimiter = "__AMUSSIS_EXTERNAL_FIXTURE__"
        payload = output if output.endswith("\n") else output + "\n"
        script = (
            "#!/bin/sh\n"
            f"cat <<'{delimiter}'\n"
            f"{payload}"
            f"{delimiter}\n"
            f"exit {exit_code}\n"
        )
        executable = bin_dir / tool
        executable.write_text(script, encoding="utf-8")
        executable.chmod(0o755)
    path = os.environ.get("PATH", os.defpath)
    return {"PATH": f"{bin_dir}{os.pathsep}{path}"}


def _make_project(
    tmp_path: Path,
    case: _AdapterCase,
    scenario: str,
) -> tuple[Path, Path]:
    root = tmp_path / scenario / "project"
    bin_dir = tmp_path / scenario / "bin"
    write_tree(root, dict(case.files))
    return root, bin_dir


def _scan(
    tmp_path: Path,
    root: Path,
    case: _AdapterCase,
    env_extra: dict[str, str],
) -> subprocess.CompletedProcess[str]:
    return run_cli(
        tmp_path,
        root,
        "scan",
        "--lang",
        case.lang,
        "--path",
        ".",
        "--no-badge",
        "--profile",
        "ci",
        "--skip-slow",
        env_extra=env_extra,
    )


def _blocker_codes(document: dict) -> set[str]:
    return {
        str(blocker.get("code"))
        for blocker in document.get("blockers", [])
        if isinstance(blocker, dict)
    }


def _state_dir_snapshot(root: Path) -> dict[str, bytes]:
    state_dir = root / ".amussis"
    return {
        path.name: path.read_bytes()
        for path in sorted(state_dir.iterdir())
        if path.name != "progression.jsonl"
    }


def _status_payloads(
    tmp_path: Path, root: Path, case: _AdapterCase
) -> tuple[dict, dict]:
    """Run plain status and explicit --lang status; both must agree."""
    payloads = []
    for prefix in ((), ("--lang", case.lang)):
        status = run_cli(
            tmp_path,
            root,
            *prefix,
            "status",
            "--json",
            "--policy",
            "mechanical-only",
        )
        assert status.returncode == 0, status.stdout + status.stderr
        payloads.append(loads_single_json(status.stdout))
    plain, explicit = payloads
    assert plain["strict_score"] == explicit["strict_score"]
    return plain, explicit


def _assert_finding_case(tmp_path: Path, case: _AdapterCase) -> None:
    root, bin_dir = _make_project(tmp_path, case, "finding")
    env_extra = _install_fake_tool(
        bin_dir,
        case.tool,
        _fixture_output(case, root),
        case.finding_exit_code,
    )
    scan = _scan(tmp_path, root, case, env_extra)
    assert scan.returncode == 0, scan.stdout + scan.stderr

    state = read_json(state_file(root))
    stored = sorted(
        (item["file"], item["detail"].get("line"), item["summary"])
        for item in state["work_items"].values()
        if item["detector"] == case.detector
    )
    expected = sorted(
        (file, line, summary) for file, line, summary in case.expected
    )
    assert stored == expected

    coverage = state["scan_coverage"][case.lang]
    assert coverage["status"] == "full"
    assert coverage["confidence"] == 1.0
    detector_coverage = coverage.get("detectors", {}).get(case.detector)
    assert detector_coverage is None or detector_coverage.get("status") == "full"
    scan_strict = state["strict_score"]
    assert scan_strict < _TARGET_STRICT_SCORE

    for status_payload in _status_payloads(tmp_path, root, case):
        assert status_payload["strict_score"] == scan_strict
        assert status_payload["strict_target"]["met"] is False
        assert "target_not_met" in _blocker_codes(
            status_payload["strict_target"]
        )
        detectors = status_payload["dimension_scores"]["Code quality"]["detectors"]
        assert case.detector in detectors
        assert detectors[case.detector]["failing"] == len(case.expected)

    state_before = _state_dir_snapshot(root)
    check = run_cli(
        tmp_path,
        root,
        "check",
        "--json",
        "--policy",
        "mechanical-only",
    )
    assert check.returncode == 3, check.stdout + check.stderr
    check_payload = loads_single_json(check.stdout)
    assert check_payload["ok"] is False
    assert check_payload["exit_code"] == 3
    assert check_payload["target"] == float(_TARGET_STRICT_SCORE)
    assert check_payload["scores"]["strict"] == scan_strict
    assert _blocker_codes(check_payload) == {"target_not_met"}
    assert _state_dir_snapshot(root) == state_before


def _assert_control_case(tmp_path: Path, case: _AdapterCase) -> None:
    root, bin_dir = _make_project(tmp_path, case, "control")
    env_extra = _install_fake_tool(
        bin_dir,
        case.tool,
        case.empty_output,
        0,
    )
    scan = _scan(tmp_path, root, case, env_extra)
    assert scan.returncode == 0, scan.stdout + scan.stderr

    state = read_json(state_file(root))
    assert state["work_items"] == {}
    coverage = state["scan_coverage"][case.lang]
    assert coverage["status"] == "full"
    assert coverage["confidence"] == 1.0
    assert all(
        record.get("status", "full") == "full"
        for record in coverage.get("detectors", {}).values()
    )
    scan_strict = state["strict_score"]
    assert scan_strict >= _TARGET_STRICT_SCORE

    for status_payload in _status_payloads(tmp_path, root, case):
        assert status_payload["strict_score"] == scan_strict
        assert status_payload["strict_target"]["met"] is True
        assert _blocker_codes(status_payload["strict_target"]) == set()

    check = run_cli(
        tmp_path,
        root,
        "check",
        "--json",
        "--policy",
        "mechanical-only",
    )
    assert check.returncode == 0, check.stdout + check.stderr
    check_payload = loads_single_json(check.stdout)
    assert check_payload["ok"] is True
    assert check_payload["exit_code"] == 0
    assert check_payload["scores"]["strict"] == scan_strict
    assert check_payload["blockers"] == []


def _assert_malformed_case(tmp_path: Path, case: _AdapterCase) -> None:
    root, bin_dir = _make_project(tmp_path, case, "malformed")
    env_extra = _install_fake_tool(
        bin_dir,
        case.tool,
        _MALFORMED_OUTPUT,
        case.finding_exit_code,
    )
    scan = _scan(tmp_path, root, case, env_extra)
    assert scan.returncode == 0, scan.stdout + scan.stderr

    state = read_json(state_file(root))
    assert all(
        item["detector"] != case.detector
        for item in state["work_items"].values()
    )
    coverage = state["scan_coverage"][case.lang]
    assert coverage["status"] == "reduced"
    assert coverage["confidence"] == 0.0
    record = coverage["detectors"][case.detector]
    assert record["status"] == "reduced"
    assert record["confidence"] == 0.0
    assert record["reason"] == "parser_error"
    assert "parser_error" in record["summary"]

    for status_payload in _status_payloads(tmp_path, root, case):
        assert case.lang in status_payload["scan_coverage"]
        assert status_payload["strict_score"] == state["strict_score"]

    check = run_cli(
        tmp_path,
        root,
        "check",
        "--json",
        "--policy",
        "mechanical-only",
    )
    assert check.returncode == 3, check.stdout + check.stderr
    check_payload = loads_single_json(check.stdout)
    assert check_payload["ok"] is False
    codes = _blocker_codes(check_payload)
    assert "coverage_reduced" in codes
    blocker = next(
        item
        for item in check_payload["blockers"]
        if item["code"] == "coverage_reduced"
    )
    languages = blocker["details"]["languages"]
    assert case.lang in languages
    assert case.detector in languages[case.lang]


@pytest.mark.parametrize("case", _ADAPTER_CASES)
def test_external_tool_fixture_end_to_end(
    tmp_path: Path, case: _AdapterCase
) -> None:
    (tmp_path / "operator-config.json").write_text(
        json.dumps({"target_strict_score": _TARGET_STRICT_SCORE}),
        encoding="utf-8",
    )
    _assert_finding_case(tmp_path, case)
    _assert_control_case(tmp_path, case)
    _assert_malformed_case(tmp_path, case)
