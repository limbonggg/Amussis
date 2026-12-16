"""Raw external-tool outputs through the shared parser and tool-phase adapter.

Realistic fixtures for clj-kondo, HLint, ShellCheck and PSScriptAnalyzer must
become findings with their structured detail. Malformed or wrong-schema output
must become an error/reduced-coverage record, never a clean zero-finding run.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis.languages._framework.generic_parts import tool_runner
from amussis.languages._framework.generic_parts.parsers import PARSERS
from amussis.languages._framework.generic_parts.tool_factories import make_tool_phase

_RAW_OUTPUTS: dict[str, str] = {
    "clj_kondo": json.dumps(
        {
            "findings": [
                {
                    "filename": "src/app.clj",
                    "row": 12,
                    "col": 7,
                    "end-row": 12,
                    "end-col": 19,
                    "level": "warning",
                    "message": "unused binding: unused-value",
                }
            ]
        }
    ),
    "hlint": json.dumps(
        [
            {
                "file": "src/Main.hs",
                "startLine": 14,
                "startColumn": 7,
                "endLine": 14,
                "endColumn": 28,
                "severity": "Warning",
                "hint": "Use infix",
                "from": "(a + b)",
                "to": "a + b",
            }
        ]
    ),
    "shellcheck": json.dumps(
        {
            "comments": [
                {
                    "file": "scripts/run.sh",
                    "line": 5,
                    "endLine": 5,
                    "column": 3,
                    "endColumn": 12,
                    "level": "info",
                    "code": 2086,
                    "message": "Double quote to prevent globbing and word splitting.",
                }
            ]
        }
    ),
    "psscriptanalyzer": json.dumps(
        [
            {
                "ScriptPath": "scripts/Deploy.ps1",
                "StartLine": 3,
                "StartColumn": 5,
                "EndLine": 3,
                "EndColumn": 32,
                "RuleName": "PSUseDeclaredVarsMoreThanAssignments",
                "Severity": "Warning",
                "Message": "The variable 'ReportPath' is assigned but never used.",
                "Extent": {
                    "StartLineNumber": 3,
                    "StartColumnNumber": 5,
                    "EndLineNumber": 3,
                    "EndColumnNumber": 32,
                },
            }
        ]
    ),
}

_WRONG_SCHEMA: dict[str, str] = {
    "clj_kondo": "[]",
    "hlint": "{}",
    "shellcheck": "[]",
    "psscriptanalyzer": "{}",
}

_CASES = (
    pytest.param(
        "clj_kondo",
        "clj_kondo_issue",
        "src/app.clj",
        12,
        "unused binding: unused-value",
        id="clj-kondo",
    ),
    pytest.param(
        "hlint",
        "hlint_suggestion",
        "src/Main.hs",
        14,
        "Use infix",
        id="hlint",
    ),
    pytest.param(
        "shellcheck",
        "shellcheck_warning",
        "scripts/run.sh",
        5,
        "Double quote to prevent globbing and word splitting.",
        id="shellcheck",
    ),
    pytest.param(
        "psscriptanalyzer",
        "psscriptanalyzer_warning",
        "scripts/Deploy.ps1",
        3,
        "The variable 'ReportPath' is assigned but never used.",
        id="psscriptanalyzer",
    ),
)


def _install_fake_tool(monkeypatch, output: str) -> None:
    monkeypatch.setattr(
        tool_runner,
        "resolve_command_argv",
        lambda cmd, **_kwargs: ["/bin/true"],
    )

    def _fake_run(argv, **kwargs):
        del kwargs
        return subprocess.CompletedProcess(argv, 0, output, "")

    monkeypatch.setattr(tool_runner, "run_bounded", _fake_run)


def _runtime_lang(expected_file: str) -> SimpleNamespace:
    return SimpleNamespace(
        detector_coverage={},
        coverage_warnings=[],
        exclusions=[],
        zone_rules=None,
        file_finder=lambda _path: [expected_file],
    )


@pytest.mark.parametrize(
    ("fmt", "tool_id", "expected_file", "expected_line", "expected_message"),
    _CASES,
)
def test_raw_output_golden_parses_and_becomes_finding(
    tmp_path: Path,
    monkeypatch,
    fmt: str,
    tool_id: str,
    expected_file: str,
    expected_line: int,
    expected_message: str,
) -> None:
    root = tmp_path / "project"
    target = root / expected_file
    target.parent.mkdir(parents=True)
    target.write_text("sample\n", encoding="utf-8")
    monkeypatch.chdir(root)
    monkeypatch.setenv("AMUSSIS_ROOT", str(root))

    parsed = PARSERS[fmt](_RAW_OUTPUTS[fmt], root)
    assert len(parsed) == 1
    assert parsed[0]["file"] == expected_file
    assert parsed[0]["line"] == expected_line
    assert parsed[0]["message"] == expected_message

    phase = make_tool_phase(
        f"{fmt} test tool",
        f"/bin/true --format {fmt}",
        fmt,
        tool_id,
        tier=2,
    )
    _install_fake_tool(monkeypatch, _RAW_OUTPUTS[fmt])
    lang = _runtime_lang(expected_file)
    issues, potentials = phase.run(root, lang)

    assert len(issues) == 1
    assert issues[0]["detector"] == tool_id
    assert issues[0]["file"] == expected_file
    assert issues[0]["summary"] == expected_message
    assert potentials[tool_id] == 1
    assert lang.detector_coverage == {}


@pytest.mark.parametrize(
    ("fmt", "tool_id", "_expected_file", "_expected_line", "_expected_message"),
    _CASES,
)
def test_malformed_or_wrong_schema_output_is_reduced_coverage_not_clean(
    tmp_path: Path,
    monkeypatch,
    fmt: str,
    tool_id: str,
    _expected_file: str,
    _expected_line: int,
    _expected_message: str,
) -> None:
    root = tmp_path / "project"
    root.mkdir()
    phase = make_tool_phase(
        f"{fmt} test tool",
        f"/bin/true --format {fmt}",
        fmt,
        tool_id,
        tier=2,
    )

    for bad_output in ("not json", _WRONG_SCHEMA[fmt]):
        _install_fake_tool(monkeypatch, bad_output)
        lang = _runtime_lang("src/example.txt")
        issues, potentials = phase.run(root, lang)

        assert issues == []
        assert potentials == {}
        record = lang.detector_coverage[tool_id]
        assert record["status"] == "reduced"
        assert record["confidence"] == 0.0
        assert record["reason"] == "parser_error"
        assert lang.coverage_warnings
