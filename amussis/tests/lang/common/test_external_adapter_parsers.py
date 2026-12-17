"""Parser and adapter contracts for clj-kondo, HLint, jarl, ShellCheck and PSSA."""

from __future__ import annotations

import base64
import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

from amussis.languages._framework.generic_parts.parsers import (
    PARSERS,
    ToolParserError,
    parse_clj_kondo,
    parse_hlint,
    parse_jarl,
    parse_psscriptanalyzer,
    parse_shellcheck,
)
from amussis.languages._framework.generic_parts.tool_runner import (
    resolve_command_argv,
    run_tool_result,
)

_FIXTURE_DIR = Path(__file__).resolve().parents[2] / "fixtures" / "external_tools"


def _fixture(name: str) -> str:
    return (_FIXTURE_DIR / name).read_text(encoding="utf-8")


def _capture_tool_spec(
    monkeypatch: pytest.MonkeyPatch, language: str
) -> dict:
    from amussis.languages._framework.generic_parts import plugin as plugin_module

    captured: list[dict] = []

    def _fake_generic_tool_lang(**kwargs):
        captured.append(kwargs)
        return None

    monkeypatch.setattr(plugin_module, "generic_tool_lang", _fake_generic_tool_lang)
    module_name = f"amussis.languages.{language}"
    spec = importlib.util.find_spec(module_name)
    if spec is None or spec.loader is None:
        raise AssertionError(f"cannot locate {module_name}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if len(captured) != 1 or len(captured[0]["tools"]) != 1:
        raise AssertionError(f"unexpected tool declaration for {language}")
    return captured[0]["tools"][0]


def _direct_argv(monkeypatch: pytest.MonkeyPatch, cmd: str) -> list[str]:
    monkeypatch.setattr(
        "amussis.languages._framework.generic_parts.tool_runner.resolve_tool_path",
        lambda *_args, **_kwargs: None,
    )
    return resolve_command_argv(cmd)


class TestCljKondoParser:
    def test_maps_findings_and_tolerates_null_positions(self):
        entries = parse_clj_kondo(_fixture("clj_kondo.json"), Path("."))
        assert len(entries) == 3
        assert entries[0] == {
            "file": "/workspace/demo/src/app/core.clj",
            "line": 12,
            "message": "unused binding: unused-value",
            "detail": {
                "column": 7,
                "level": "warning",
                "end_line": 12,
                "end_column": 19,
            },
        }
        assert entries[1]["line"] == 0
        assert entries[1]["detail"]["column"] is None
        assert entries[1]["detail"]["end_line"] is None
        assert entries[1]["detail"]["end_column"] is None
        assert entries[2]["file"] == "/workspace/demo/src/app/other.cljc"
        assert entries[2]["line"] == 0
        assert entries[2]["detail"]["column"] == 3

    def test_empty_findings_is_valid_empty(self):
        assert parse_clj_kondo('{"findings": []}', Path(".")) == []

    @pytest.mark.parametrize(
        "payload",
        [
            "[]",
            '{"summary": {}}',
            '{"findings": null}',
            '{"findings": {}}',
            '{"findings": ["bad"]}',
            '{"findings": [{"filename": "a.clj", "message": "x", "row": "NaN"}]}',
            "not json",
        ],
    )
    def test_rejects_wrong_shape(self, payload):
        with pytest.raises(ToolParserError):
            parse_clj_kondo(payload, Path("."))


class TestHlintParser:
    def test_maps_ideas_including_null_replacement(self):
        entries = parse_hlint(_fixture("hlint.json"), Path("."))
        assert len(entries) == 2
        assert entries[0] == {
            "file": "src/Main.hs",
            "line": 14,
            "message": "Use infix",
            "detail": {
                "hint": "Use infix",
                "severity": "Warning",
                "column": 7,
                "end_line": 14,
                "end_column": 28,
            },
        }
        assert entries[1]["file"] == "src/Nested/Util.hs"
        assert entries[1]["message"] == "Redundant bracket"
        assert entries[1]["detail"]["column"] == 11

    def test_falls_back_to_message_when_hint_missing(self):
        payload = [
            {
                "file": "A.hs",
                "message": "Custom hint",
                "startLine": 2,
                "startColumn": 1,
            }
        ]
        entries = parse_hlint(json.dumps(payload), Path("."))
        assert entries[0]["message"] == "Custom hint"
        assert entries[0]["detail"]["column"] == 1
        assert entries[0]["detail"]["end_line"] is None

    def test_empty_array_is_valid_empty(self):
        assert parse_hlint("[]", Path(".")) == []

    @pytest.mark.parametrize(
        "payload",
        [
            "{}",
            "[1]",
            '[{"file": "A.hs", "startLine": 1}]',
            '[{"file": "A.hs", "hint": "x"}]',
            '[{"hint": "x", "startLine": 1}]',
            "not json",
        ],
    )
    def test_rejects_wrong_shape(self, payload):
        with pytest.raises(ToolParserError):
            parse_hlint(payload, Path("."))


class TestJarlParser:
    def test_maps_json_diagnostics(self):
        payload = json.dumps(
            {
                "diagnostics": [
                    {
                        "message": {
                            "name": "any_is_na",
                            "body": "Use anyNA() instead of any(is.na()).",
                            "suggestion": "anyNA(x)",
                        },
                        "filename": "src/sample.R",
                        "range": {"start": 0, "end": 3},
                        "location": {"row": 2, "column": 4},
                        "fix": {"edits": [], "to_skip": True, "safety": "none"},
                    }
                ],
                "errors": [],
            }
        )
        entries = parse_jarl(payload, Path("."))
        assert entries == [
            {
                "file": "src/sample.R",
                "line": 2,
                "message": "[any_is_na] Use anyNA() instead of any(is.na()).",
                "detail": {
                    "column": 5,
                    "rule": "any_is_na",
                    "suggestion": "anyNA(x)",
                },
            }
        ]

    def test_empty_diagnostics_is_valid_empty(self):
        assert parse_jarl(json.dumps({"diagnostics": [], "errors": []}), Path(".")) == []

    @pytest.mark.parametrize(
        "payload",
        [
            "not json",
            "[]",
            "{}",
            '{"diagnostics": {}}',
            '{"diagnostics": [1]}',
            '{"diagnostics": [{"message": {"body": "b"},'
            ' "filename": "a.R", "location": {"row": 1, "column": 0}}]}',
            '{"diagnostics": [{"message": {"name": "r", "body": "b"},'
            ' "location": {"row": 1, "column": 0}}]}',
            '{"diagnostics": [{"message": {"name": "r", "body": "b"},'
            ' "filename": "a.R"}]}',
            '{"diagnostics": [{"message": {"name": "r", "body": "b"},'
            ' "filename": "a.R", "location": {"row": "x", "column": 0}}]}',
        ],
    )
    def test_rejects_wrong_shape(self, payload):
        with pytest.raises(ToolParserError):
            parse_jarl(payload, Path("."))


class TestShellcheckParser:
    def test_maps_json1_comments_with_fix_payload(self):
        entries = parse_shellcheck(_fixture("shellcheck.json"), Path("."))
        assert len(entries) == 2
        assert entries[0] == {
            "file": "scripts/deploy/run.sh",
            "line": 5,
            "message": "Double quote to prevent globbing and word splitting.",
            "detail": {
                "column": 3,
                "end_line": 5,
                "end_column": 12,
                "code": 2086,
                "level": "info",
            },
        }
        assert entries[1]["detail"]["code"] == 2148
        assert entries[1]["detail"]["level"] == "style"

    def test_empty_comments_is_valid_empty(self):
        assert parse_shellcheck('{"comments": []}', Path(".")) == []

    @pytest.mark.parametrize(
        "payload",
        [
            "[]",
            "{}",
            '{"comments": null}',
            '{"comments": {}}',
            '{"comments": ["bad"]}',
            '{"comments": [{"file": "a.sh", "message": "x"}]}',
            '{"comments": [{"file": "a.sh", "line": 1}]}',
            "not json",
        ],
    )
    def test_rejects_wrong_shape(self, payload):
        with pytest.raises(ToolParserError):
            parse_shellcheck(payload, Path("."))


class TestPowershellParser:
    def test_maps_script_path_and_extent_fields(self):
        entries = parse_psscriptanalyzer(
            _fixture("psscriptanalyzer.json"), Path(".")
        )
        assert entries == [
            {
                "file": "/workspace/demo/scripts/deploy/Send-Report.ps1",
                "line": 3,
                "message": "The variable 'ReportPath' is assigned but never used.",
                "detail": {
                    "column": 5,
                    "end_line": 3,
                    "end_column": 32,
                    "rule": "PSUseDeclaredVarsMoreThanAssignments",
                    "severity": "Warning",
                },
            }
        ]

    def test_accepts_raw_extent_records_without_script_name_fallback(self):
        payload = [
            {
                "ScriptPath": "/repo/scripts/nested/Deploy.ps1",
                "Extent": {
                    "StartLineNumber": 8,
                    "StartColumnNumber": 2,
                    "EndLineNumber": 8,
                    "EndColumnNumber": 14,
                },
                "RuleName": "PSAvoidUsingWriteHost",
                "Message": "Avoid using Write-Host.",
                "Severity": "Warning",
                "ScriptName": "Deploy.ps1",
            }
        ]
        entries = parse_psscriptanalyzer(json.dumps(payload), Path("."))
        assert entries[0]["file"] == "/repo/scripts/nested/Deploy.ps1"
        assert entries[0]["line"] == 8
        assert entries[0]["detail"]["column"] == 2
        assert entries[0]["detail"]["end_column"] == 14

    @pytest.mark.parametrize(
        ("template", "expected_count"),
        [("[]", 0), ("[SINGLE]", 1), ("[SINGLE, SECOND]", 2)],
    )
    def test_handles_empty_single_and_multi_arrays(
        self, template, expected_count
    ):
        single = json.loads(_fixture("psscriptanalyzer.json"))[0]
        second = {**single, "ScriptPath": "/workspace/demo/scripts/other.psm1"}
        payload = template.replace("SINGLE", json.dumps(single)).replace(
            "SECOND", json.dumps(second)
        )
        entries = parse_psscriptanalyzer(payload, Path("."))
        assert len(entries) == expected_count

    def test_empty_array_is_valid_empty(self):
        assert parse_psscriptanalyzer("[]", Path(".")) == []

    @pytest.mark.parametrize(
        "payload",
        [
            "{}",
            "not json",
            '[{"ScriptName": "Deploy.ps1", "StartLine": 1, "Message": "x"}]',
            '[{"ScriptPath": "/repo/a.ps1", "StartLine": 1}]',
            '[{"ScriptPath": "/repo/a.ps1", "Message": "x", "StartLine": "NaN"}]',
            '[{"ScriptPath": "/repo/a.ps1", "Message": "x"}]',
            "[1]",
        ],
    )
    def test_rejects_wrong_shape(self, payload):
        with pytest.raises(ToolParserError):
            parse_psscriptanalyzer(payload, Path("."))


def test_new_formats_are_registered_in_parser_catalog():
    assert PARSERS["clj_kondo"] is parse_clj_kondo
    assert PARSERS["hlint"] is parse_hlint
    assert PARSERS["jarl"] is parse_jarl
    assert PARSERS["shellcheck"] is parse_shellcheck
    assert PARSERS["psscriptanalyzer"] is parse_psscriptanalyzer


@pytest.mark.parametrize(
    ("parser", "output"),
    [
        (parse_clj_kondo, "[]"),
        (parse_hlint, "{}"),
        (parse_shellcheck, "[]"),
        (parse_psscriptanalyzer, "{}"),
    ],
)
def test_runner_reports_wrong_shape_as_error_not_clean(
    parser, output, tmp_path
):
    result = run_tool_result(
        "/bin/true",
        tmp_path,
        parser,
        run_subprocess=lambda *args, **kwargs: subprocess.CompletedProcess(
            "fake", 0, output, ""
        ),
    )
    assert result.status == "error"
    assert result.error_kind == "parser_error"
    assert result.entries == []


class TestAdapterToolSpecs:
    def test_clojure_spec_uses_json_config_without_repo_cache(self, monkeypatch):
        tool = _capture_tool_spec(monkeypatch, "clojure")
        assert tool["fmt"] == "clj_kondo"
        assert tool["accepted_exit_codes"] == [0, 2, 3]
        argv = _direct_argv(monkeypatch, tool["cmd"])
        assert argv == [
            "clj-kondo",
            "--lint",
            ".",
            "--config",
            "{:output {:format :json :canonical-paths true :summary false}}",
            "--cache",
            "false",
        ]

    def test_haskell_spec_uses_json_without_exit_code(self, monkeypatch):
        tool = _capture_tool_spec(monkeypatch, "haskell")
        assert tool["fmt"] == "hlint"
        assert tool["cmd"] == "hlint --json --no-exit-code ."
        assert "accepted_exit_codes" not in tool

    def test_bash_spec_uses_json1_target_files_without_shell_pipeline(
        self, monkeypatch
    ):
        tool = _capture_tool_spec(monkeypatch, "bash")
        assert tool["fmt"] == "shellcheck"
        assert tool["target_files"] is True
        assert tool["accepted_exit_codes"] == [0, 1]
        cmd = tool["cmd"]
        assert cmd == "shellcheck --format=json1 --source-path=SCRIPTDIR"
        assert "find" not in cmd
        assert "xargs" not in cmd
        assert "2>/dev/null" not in cmd
        assert _direct_argv(monkeypatch, cmd) == [
            "shellcheck",
            "--format=json1",
            "--source-path=SCRIPTDIR",
        ]

    def test_powershell_spec_projects_script_path_extent_json(self, monkeypatch):
        tool = _capture_tool_spec(monkeypatch, "powershell")
        assert tool["fmt"] == "psscriptanalyzer"
        argv = _direct_argv(monkeypatch, tool["cmd"])
        assert argv[:5] == [
            "pwsh",
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-EncodedCommand",
        ]
        script = base64.b64decode(argv[5]).decode("utf-16-le")
        assert "Invoke-ScriptAnalyzer -Path . -Recurse" in script
        assert "ScriptPath" in script
        assert "ScriptName" not in script
        for field in (
            "Extent.StartLineNumber",
            "Extent.StartColumnNumber",
            "Extent.EndLineNumber",
            "Extent.EndColumnNumber",
            "RuleName",
            "Message",
            "Severity",
        ):
            assert field in script
        assert "ConvertTo-Json -Depth 5 -AsArray -EnumsAsStrings" in script
        assert "accepted_exit_codes" not in tool
