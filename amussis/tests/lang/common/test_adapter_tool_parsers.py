"""Real-shape output fixtures for the generic tool adapters behind four plugins.

Each adapter is exercised twice: its parser on the output the tool actually
documents (not a shape ``parse_json`` happens to accept), and its registered
phase end to end with a fake subprocess result, proving a finding reaches an
Issue instead of the silent clean zero these adapters used to produce.
"""

from __future__ import annotations

import json
import os
import subprocess
from types import SimpleNamespace

import pytest

from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.languages import get_lang
from amussis.languages._framework.generic_parts import tool_factories, tool_runner
from amussis.languages._framework.generic_parts.parsers import (
    PARSERS,
    ToolParserError,
)
from amussis.languages._framework.generic_parts.tool_result import ToolRunResult
from amussis.languages._framework.generic_parts.tool_runner import (
    resolve_command_argv,
)

HLINT_OUTPUT = json.dumps(
    [
        {
            "module": "Main",
            "decl": "main",
            "severity": "Warning",
            "hint": "Redundant bracket",
            "details": "Found:\n  (1 + 2)\nWhy not:\n  1 + 2",
            "file": "src/Main.hs",
            "startLine": 4,
            "startColumn": 9,
            "endLine": 4,
            "endColumn": 14,
            "refactorings": [],
        },
        {
            "module": "Main",
            "decl": "greet",
            "severity": "Suggestion",
            "hint": "Use mapM_",
            "details": "Found:\n  mapM putStrLn xs\nWhy not:\n  mapM_ putStrLn xs",
            "file": "src/Main.hs",
            "startLine": 9,
            "startColumn": 1,
            "endLine": 9,
            "endColumn": 12,
            "refactorings": [],
        },
    ]
)

CLJ_KONDO_OUTPUT = json.dumps(
    {
        "findings": [
            {
                "filename": "src/app/core.clj",
                "row": 7,
                "col": 3,
                "level": "warning",
                "message": "unused binding: x",
                "type": "unused-binding",
            },
            {
                "filename": "src/app/core.clj",
                "row": 11,
                "col": 1,
                "level": "error",
                "message": "unresolved symbol: nope",
                "type": "unresolved-symbol",
            },
        ],
        "summary": {"error": 1, "warning": 1, "info": 0, "type": "summary"},
    }
)

PERLCRITIC_VERBOSE_OUTPUT = (
    "lib/Foo.pm:3:1: Code before strictures are enabled (Severity: 5)\n"
    "lib/Bar.pm:12:5: Bareword file handle opened (Severity: 4)\n"
)

# What perlcritic prints without ``--verbose``: no file prefix, so the gnu
# parser cannot attribute the violation to a file.
PERLCRITIC_DEFAULT_OUTPUT = (
    "Code before strictures are enabled at line 3, column 1.  (Severity: 5)\n"
)

PSSA_OUTPUT = json.dumps(
    [
        {
            "RuleName": "PSAvoidUsingWriteHost",
            "Severity": 2,
            "ScriptName": "Deploy.ps1",
            "ScriptPath": "/repo/scripts/Deploy.ps1",
            "Line": 12,
            "Column": 5,
            "Message": "Avoid using Write-Host because it might not work in all hosts.",
            "SuggestedCorrections": [],
        },
        {
            "RuleName": "PSUseDeclaredVarsMoreThanAssignments",
            "Severity": 1,
            "ScriptName": "Deploy.ps1",
            "ScriptPath": "/repo/scripts/Deploy.ps1",
            "Line": 20,
            "Column": 9,
            "Message": "The variable 'retries' is assigned but never used.",
        },
    ]
)


def _phase(lang_name: str, detector_id: str):
    cfg = get_lang(lang_name)
    return next(p for p in cfg.phases if detector_id in p.detector_ids)


def _run_phase(
    monkeypatch,
    tmp_path,
    lang_name: str,
    detector_id: str,
    stdout: str,
    returncode: int = 1,
):
    completed = subprocess.CompletedProcess(
        args="tool", returncode=returncode, stdout=stdout, stderr=""
    )
    monkeypatch.setattr(tool_runner, "run_bounded", lambda *_a, **_k: completed)
    monkeypatch.setattr(
        tool_runner, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/tool"
    )
    with runtime_scope(RuntimeContext(project_root=tmp_path, exclusions=())):
        return _phase(lang_name, detector_id).run(
            tmp_path, SimpleNamespace(exclusions=())
        )


def _registered_command(monkeypatch, tmp_path, lang_name: str, detector_id: str) -> str:
    captured: dict[str, str] = {}

    def fake_run_tool_result(cmd, *_args, **_kwargs):
        captured["cmd"] = cmd
        return ToolRunResult(entries=[], status="empty")

    monkeypatch.setattr(tool_factories, "run_tool_result", fake_run_tool_result)
    _phase(lang_name, detector_id).run(tmp_path, SimpleNamespace(exclusions=()))
    return captured["cmd"]


class TestHlint:
    def test_json_ideas_parse_to_findings(self, tmp_path):
        assert "hlint" in PARSERS
        entries = PARSERS["hlint"](HLINT_OUTPUT, tmp_path)
        assert entries == [
            {"file": "src/Main.hs", "line": 4, "message": "Redundant bracket"},
            {"file": "src/Main.hs", "line": 9, "message": "Use mapM_"},
        ]

    def test_empty_array_is_clean(self, tmp_path):
        assert PARSERS["hlint"]("[]", tmp_path) == []

    @pytest.mark.parametrize("output", ["{}", "[1]"])
    def test_wrong_shape_fails_closed(self, tmp_path, output):
        with pytest.raises(ToolParserError):
            PARSERS["hlint"](output, tmp_path)

    @pytest.mark.parametrize(
        "output",
        [
            '[{"file": "src/Main.hs"}]',
            '[{"file": "src/Main.hs", "startLine": 4}]',
        ],
    )
    def test_incomplete_rows_are_skipped(self, tmp_path, output):
        assert PARSERS["hlint"](output, tmp_path) == []

    def test_valid_idea_survives_incomplete_siblings(self, tmp_path):
        output = json.dumps(
            [
                {"file": "src/Main.hs", "startLine": None, "hint": "No line"},
                {
                    "file": "src/Main.hs",
                    "startLine": 4,
                    "hint": "Redundant bracket",
                },
                {"file": "src/Main.hs", "startLine": 9},
            ]
        )
        assert PARSERS["hlint"](output, tmp_path) == [
            {"file": "src/Main.hs", "line": 4, "message": "Redundant bracket"}
        ]

    def test_finding_surfaces_through_the_phase(self, monkeypatch, tmp_path):
        issues, signals = _run_phase(
            monkeypatch, tmp_path, "haskell", "hlint_suggestion", HLINT_OUTPUT
        )
        assert [(issue["file"], issue["summary"]) for issue in issues] == [
            ("src/Main.hs", "Redundant bracket"),
            ("src/Main.hs", "Use mapM_"),
        ]
        assert signals == {"hlint_suggestion": 2}


class TestCljKondo:
    def test_findings_object_parses_to_findings(self, tmp_path):
        assert "clj_kondo" in PARSERS
        entries = PARSERS["clj_kondo"](CLJ_KONDO_OUTPUT, tmp_path)
        assert entries == [
            {
                "file": "src/app/core.clj",
                "line": 7,
                "message": "unused binding: x",
            },
            {
                "file": "src/app/core.clj",
                "line": 11,
                "message": "unresolved symbol: nope",
            },
        ]

    def test_empty_findings_are_clean(self, tmp_path):
        output = json.dumps({"findings": [], "summary": {"error": 0}})
        assert PARSERS["clj_kondo"](output, tmp_path) == []

    @pytest.mark.parametrize(
        "output",
        ["[]", "{}", '{"findings": {}}', '{"findings": ["oops"]}'],
    )
    def test_wrong_shape_fails_closed(self, tmp_path, output):
        with pytest.raises(ToolParserError):
            PARSERS["clj_kondo"](output, tmp_path)

    @pytest.mark.parametrize(
        "output",
        [
            '{"findings": [{"filename": "a.clj"}]}',
            '{"findings": [{"filename": "a.clj", "row": 1}]}',
        ],
    )
    def test_incomplete_rows_are_skipped(self, tmp_path, output):
        assert PARSERS["clj_kondo"](output, tmp_path) == []

    def test_valid_finding_survives_incomplete_siblings(self, tmp_path):
        output = json.dumps(
            {
                "findings": [
                    {
                        "filename": "src/app/core.clj",
                        "row": None,
                        "message": "no row",
                    },
                    {
                        "filename": "src/app/core.clj",
                        "row": 7,
                        "message": "unused binding: x",
                    },
                    {"filename": "src/app/core.clj", "row": 11},
                ]
            }
        )
        assert PARSERS["clj_kondo"](output, tmp_path) == [
            {
                "file": "src/app/core.clj",
                "line": 7,
                "message": "unused binding: x",
            }
        ]

    def test_finding_surfaces_through_the_phase(self, monkeypatch, tmp_path):
        issues, signals = _run_phase(
            monkeypatch, tmp_path, "clojure", "clj_kondo_issue", CLJ_KONDO_OUTPUT
        )
        assert [(issue["file"], issue["summary"]) for issue in issues] == [
            ("src/app/core.clj", "unused binding: x"),
            ("src/app/core.clj", "unresolved symbol: nope"),
        ]
        assert signals == {"clj_kondo_issue": 2}


class TestPerlcritic:
    def test_command_requests_a_file_prefixed_format(self, monkeypatch, tmp_path):
        cmd = _registered_command(monkeypatch, tmp_path, "perl", "perlcritic_violation")
        assert "--verbose" in cmd
        assert "%g:%L:%c: %m" in cmd
        assert "%f:%l:%c" not in cmd

    def test_verbose_format_stays_one_argv_token(self, monkeypatch, tmp_path):
        cmd = _registered_command(monkeypatch, tmp_path, "perl", "perlcritic_violation")
        monkeypatch.setattr(
            tool_runner, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/tool"
        )
        argv = resolve_command_argv(cmd, scan_root=tmp_path)
        assert argv[0] == "/usr/bin/tool"
        assert argv[argv.index("--verbose") + 1] == "%g:%L:%c: %m\\n"
        assert "/bin/sh" not in argv and "cmd.exe" not in argv

    def test_verbose_output_parses_with_the_gnu_parser(self, tmp_path):
        entries = PARSERS["gnu"](PERLCRITIC_VERBOSE_OUTPUT, tmp_path)
        assert entries == [
            {
                "file": "lib/Foo.pm",
                "line": 3,
                "message": "Code before strictures are enabled (Severity: 5)",
            },
            {
                "file": "lib/Bar.pm",
                "line": 12,
                "message": "Bareword file handle opened (Severity: 4)",
            },
        ]

    def test_finding_surfaces_through_the_phase(self, monkeypatch, tmp_path):
        def fake_perlcritic(argv, **_kwargs):
            # The real tool prints the requested --verbose format; without it
            # (the defect) every violation lacks its file prefix.
            verbose = "--verbose" in argv and any(
                "%g:%L:%c" in arg for arg in argv
            )
            output = (
                PERLCRITIC_VERBOSE_OUTPUT if verbose else PERLCRITIC_DEFAULT_OUTPUT
            )
            return subprocess.CompletedProcess(argv, 1, stdout=output, stderr="")

        monkeypatch.setattr(tool_runner, "run_bounded", fake_perlcritic)
        monkeypatch.setattr(
            tool_runner, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/tool"
        )
        with runtime_scope(RuntimeContext(project_root=tmp_path, exclusions=())):
            issues, signals = _phase("perl", "perlcritic_violation").run(
                tmp_path, SimpleNamespace(exclusions=())
            )
        assert [(issue["file"], issue["summary"]) for issue in issues] == [
            ("lib/Foo.pm", "Code before strictures are enabled (Severity: 5)"),
            ("lib/Bar.pm", "Bareword file handle opened (Severity: 4)"),
        ]
        assert signals == {"perlcritic_violation": 2}

    def test_line_directive_cannot_spoof_finding_into_excluded_path(
        self, monkeypatch, tmp_path
    ):
        source = tmp_path / "lib" / "Foo.pm"
        source.parent.mkdir(parents=True)
        source.write_text(
            "#!/usr/bin/perl\n"
            '#line 7 "node_modules/hidden/Foo.pm"\n'
            "my $x = 1;\n"
        )
        lines = source.read_text().splitlines()
        physical_line = next(
            index for index, line in enumerate(lines, start=1) if "my $x" in line
        )
        directive = next(line for line in lines if line.startswith("#line "))
        _, logical_line_text, logical_file = directive.split(maxsplit=2)
        logical_line = int(logical_line_text)
        logical_path = logical_file.strip('"')
        summary = "Code before strictures are enabled"

        def fake_perlcritic(argv, **_kwargs):
            fmt = argv[argv.index("--verbose") + 1]
            if "%g" in fmt and "%L" in fmt:
                location = f"lib/Foo.pm:{physical_line}:1"
            else:
                location = f"{logical_path}:{logical_line}:1"
            return subprocess.CompletedProcess(
                argv, 1, stdout=f"{location}: {summary}\n", stderr=""
            )

        monkeypatch.setattr(tool_runner, "run_bounded", fake_perlcritic)
        monkeypatch.setattr(
            tool_runner, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/tool"
        )
        lang = SimpleNamespace(
            exclusions=(), detector_coverage={}, coverage_warnings=[]
        )
        with runtime_scope(RuntimeContext(project_root=tmp_path, exclusions=())):
            issues, signals = _phase("perl", "perlcritic_violation").run(
                tmp_path, lang
            )

        assert [(issue["file"], issue["summary"]) for issue in issues] == [
            ("lib/Foo.pm", summary)
        ]
        assert signals == {"perlcritic_violation": 1}

    def test_batch_shim_refusal_degrades_to_tool_error(
        self, monkeypatch, tmp_path
    ):
        def boom(*_args, **_kwargs):
            raise AssertionError("a refused batch shim must not spawn")

        monkeypatch.setattr(
            tool_runner,
            "resolve_tool_path",
            lambda *_a, **_k: r"C:\tools\perlcritic.bat",
        )
        monkeypatch.setattr(tool_runner, "run_bounded", boom)
        monkeypatch.setattr("amussis.base.exec_resolution.os.name", "nt")
        lang = SimpleNamespace(
            exclusions=(), detector_coverage={}, coverage_warnings=[]
        )
        with runtime_scope(RuntimeContext(project_root=tmp_path, exclusions=())):
            issues, signals = _phase("perl", "perlcritic_violation").run(
                tmp_path, lang
            )

        assert issues == []
        assert signals == {}
        record = lang.detector_coverage["perlcritic_violation"]
        assert record["status"] == "reduced"
        assert record["reason"] == "unsafe_tool_invocation"
        assert "unsafe_tool_invocation" in record["summary"]
        assert "native executable" in record["summary"]
        assert "native executable" in record["remediation"]


class TestPSScriptAnalyzer:
    def test_diagnostics_parse_with_script_path(self, tmp_path):
        assert "psscriptanalyzer" in PARSERS
        entries = PARSERS["psscriptanalyzer"](PSSA_OUTPUT, tmp_path)
        assert entries == [
            {
                "file": "/repo/scripts/Deploy.ps1",
                "line": 12,
                "message": (
                    "Avoid using Write-Host because it might not work in all hosts."
                ),
                "detail": {"rule": "PSAvoidUsingWriteHost"},
            },
            {
                "file": "/repo/scripts/Deploy.ps1",
                "line": 20,
                "message": "The variable 'retries' is assigned but never used.",
                "detail": {"rule": "PSUseDeclaredVarsMoreThanAssignments"},
            },
        ]

    def test_empty_array_is_clean(self, tmp_path):
        assert PARSERS["psscriptanalyzer"]("[]", tmp_path) == []

    @pytest.mark.parametrize(
        "output",
        ["{}", '{"ScriptName": "Deploy.ps1"}', "[1]"],
    )
    def test_wrong_shape_fails_closed(self, tmp_path, output):
        with pytest.raises(ToolParserError):
            PARSERS["psscriptanalyzer"](output, tmp_path)

    @pytest.mark.parametrize(
        "output",
        [
            '[{"ScriptName": "Deploy.ps1", "Line": 12}]',
            '[{"ScriptPath": "/repo/Deploy.ps1", "Message": "no line"}]',
        ],
    )
    def test_incomplete_rows_are_skipped(self, tmp_path, output):
        assert PARSERS["psscriptanalyzer"](output, tmp_path) == []

    def test_null_line_row_is_skipped_but_valid_sibling_survives(self, tmp_path):
        output = json.dumps(
            [
                {
                    "ScriptPath": "/repo/scripts/Deploy.ps1",
                    "Line": None,
                    "Message": "file-level diagnostic.",
                },
                {
                    "RuleName": "PSAvoidUsingWriteHost",
                    "ScriptPath": "/repo/scripts/Deploy.ps1",
                    "Line": 12,
                    "Message": "Avoid using Write-Host.",
                },
            ]
        )
        assert PARSERS["psscriptanalyzer"](output, tmp_path) == [
            {
                "file": "/repo/scripts/Deploy.ps1",
                "line": 12,
                "message": "Avoid using Write-Host.",
                "detail": {"rule": "PSAvoidUsingWriteHost"},
            }
        ]

    def test_script_name_only_row_is_not_used(self, tmp_path):
        output = json.dumps(
            [
                {
                    "ScriptName": "Deploy.ps1",
                    "Line": 12,
                    "Message": "Basename only must not name a file.",
                },
                {
                    "ScriptPath": "/repo/scripts/Deploy.ps1",
                    "Line": 20,
                    "Message": "Valid finding.",
                },
            ]
        )
        assert PARSERS["psscriptanalyzer"](output, tmp_path) == [
            {
                "file": "/repo/scripts/Deploy.ps1",
                "line": 20,
                "message": "Valid finding.",
            }
        ]

    @pytest.mark.parametrize("platform", ["posix", "nt"])
    def test_command_is_direct_argv_on_every_platform(
        self, monkeypatch, tmp_path, platform
    ):
        cmd = _registered_command(
            monkeypatch, tmp_path, "powershell", "psscriptanalyzer_warning"
        )
        if platform == "nt":
            # Only the runner's platform switch is simulated: flipping the
            # real os.name would turn pathlib into WindowsPath on POSIX.
            monkeypatch.setattr(
                tool_runner, "os", SimpleNamespace(name="nt", path=os.path)
            )
        monkeypatch.setattr(
            tool_runner, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/pwsh"
        )
        argv = resolve_command_argv(cmd, scan_root=tmp_path)
        assert argv == [
            "/usr/bin/pwsh",
            "-NoProfile",
            "-Command",
            (
                "Invoke-ScriptAnalyzer -Path . -Recurse"
                " | ConvertTo-Json -Depth 4 -AsArray"
            ),
        ]
        assert "/bin/sh" not in argv and "cmd.exe" not in argv

    def test_finding_surfaces_through_the_phase(self, monkeypatch, tmp_path):
        script = tmp_path / "scripts" / "Deploy.ps1"
        script.parent.mkdir()
        script.touch()
        output = json.dumps(
            [
                {
                    "RuleName": "PSAvoidUsingWriteHost",
                    "Severity": 2,
                    "ScriptName": "Deploy.ps1",
                    "ScriptPath": str(script),
                    "Line": 12,
                    "Column": 5,
                    "Message": "Avoid using Write-Host.",
                }
            ]
        )
        issues, signals = _run_phase(
            monkeypatch, tmp_path, "powershell", "psscriptanalyzer_warning", output
        )
        assert [(issue["file"], issue["summary"]) for issue in issues] == [
            ("scripts/Deploy.ps1", "Avoid using Write-Host.")
        ]
        assert signals == {"psscriptanalyzer_warning": 1}
