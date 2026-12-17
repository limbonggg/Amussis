"""Tests for the generic language plugin system."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from amussis.languages._framework.generic_support.core import (
    generic_lang,
    make_file_finder,
    make_tool_phase,
    parse_cargo,
    parse_eslint,
    parse_gnu,
    parse_golangci,
    parse_json,
    parse_ktlint,
    parse_rubocop,
)
from amussis.languages._framework.generic_parts.tool_factories import make_detect_fn
from amussis.languages._framework.generic_parts.parsers import (
    ToolParserError,
    parse_credo,
    parse_next_lint,
    parse_phpstan,
)
from amussis.languages._framework.generic_parts.tool_runner import (
    resolve_command_argv,
    run_tool_result,
)
from amussis.languages._framework.generic_parts.tool_spec import (
    normalize_tool_specs,
)


class TestParseGnu:
    def test_extracts_file_line_message(self):
        output = "src/main.go:42: undefined: foo\nsrc/util.go:10: unused variable\n"
        entries = parse_gnu(output, Path("."))
        assert len(entries) == 2
        assert entries[0] == {"file": "src/main.go", "line": 42, "message": "undefined: foo"}
        assert entries[1] == {"file": "src/util.go", "line": 10, "message": "unused variable"}

    def test_handles_col_number(self):
        output = "src/main.go:42:5: error: something wrong\n"
        entries = parse_gnu(output, Path("."))
        assert len(entries) == 1
        assert entries[0]["file"] == "src/main.go"
        assert entries[0]["line"] == 42
        assert entries[0]["message"] == "error: something wrong"

    def test_skips_non_matching_lines(self):
        output = "Running checks...\nsrc/main.go:42: error\nDone.\n"
        entries = parse_gnu(output, Path("."))
        assert len(entries) == 1

    def test_empty_output(self):
        assert parse_gnu("", Path(".")) == []


class TestParseGolangci:
    def test_extracts_issues(self):
        data = {
            "Issues": [
                {
                    "Pos": {"Filename": "main.go", "Line": 10, "Column": 5},
                    "Text": "unused variable",
                }
            ]
        }
        entries = parse_golangci(json.dumps(data), Path("."))
        assert len(entries) == 1
        assert entries[0] == {"file": "main.go", "line": 10, "message": "unused variable"}

    def test_handles_empty_issues(self):
        entries = parse_golangci(json.dumps({"Issues": []}), Path("."))
        assert entries == []

    def test_handles_null_issues(self):
        entries = parse_golangci(json.dumps({"Issues": None}), Path("."))
        assert entries == []

    def test_invalid_json(self):
        with pytest.raises(ToolParserError):
            parse_golangci("not json", Path("."))

    def test_rejects_issue_with_non_numeric_line(self):
        data = {
            "Issues": [
                {
                    "Pos": {"Filename": "main.go", "Line": "NaN"},
                    "Text": "bad line",
                }
            ]
        }
        with pytest.raises(ToolParserError):
            parse_golangci(json.dumps(data), Path("."))

    @pytest.mark.parametrize(
        "payload",
        [
            "[]",
            "{}",
            '{"Issues": {}}',
            '{"Issues": ["bad"]}',
            '{"Issues": [{"Text": "x"}]}',
        ],
    )
    def test_rejects_wrong_shape(self, payload):
        with pytest.raises(ToolParserError):
            parse_golangci(payload, Path("."))


class TestParseJson:
    def test_extracts_with_field_aliases(self):
        data = [
            {"file": "a.swift", "line": 1, "message": "warning"},
            {"filename": "b.swift", "line_no": 2, "text": "error"},
            {"path": "c.swift", "row": 3, "reason": "hint"},
        ]
        entries = parse_json(json.dumps(data), Path("."))
        assert len(entries) == 3
        assert entries[0] == {"file": "a.swift", "line": 1, "message": "warning"}
        assert entries[1] == {"file": "b.swift", "line": 2, "message": "error"}
        assert entries[2] == {"file": "c.swift", "line": 3, "message": "hint"}

    def test_empty_array_is_valid(self):
        assert parse_json("[]", Path(".")) == []

    def test_rejects_items_without_file(self):
        data = [{"line": 1, "message": "no file"}]
        with pytest.raises(ToolParserError):
            parse_json(json.dumps(data), Path("."))

    def test_invalid_json(self):
        with pytest.raises(ToolParserError):
            parse_json("not json", Path("."))

    def test_rejects_non_array(self):
        with pytest.raises(ToolParserError):
            parse_json(json.dumps({"key": "value"}), Path("."))

    def test_rejects_non_object_entries(self):
        with pytest.raises(ToolParserError):
            parse_json("[1]", Path("."))

    def test_rejects_rows_with_non_numeric_line(self):
        data = [{"file": "a.swift", "line": "NaN", "message": "warning"}]
        with pytest.raises(ToolParserError):
            parse_json(json.dumps(data), Path("."))


class TestParseRubocop:
    def test_flattens_offenses(self):
        data = {
            "files": [
                {
                    "path": "app/models/user.rb",
                    "offenses": [
                        {
                            "location": {"line": 5, "column": 1},
                            "message": "Line too long",
                        },
                        {
                            "location": {"line": 10},
                            "message": "Missing frozen string",
                        },
                    ],
                },
                {
                    "path": "app/models/post.rb",
                    "offenses": [
                        {
                            "location": {"line": 1},
                            "message": "Use def with parentheses",
                        }
                    ],
                },
            ]
        }
        entries = parse_rubocop(json.dumps(data), Path("."))
        assert len(entries) == 3
        assert entries[0] == {"file": "app/models/user.rb", "line": 5, "message": "Line too long"}
        assert entries[2] == {
            "file": "app/models/post.rb",
            "line": 1,
            "message": "Use def with parentheses",
        }

    def test_empty_files(self):
        assert parse_rubocop(json.dumps({"files": []}), Path(".")) == []

    def test_invalid_json(self):
        with pytest.raises(ToolParserError):
            parse_rubocop("not json", Path("."))

    @pytest.mark.parametrize(
        "payload",
        [
            "[]",
            "{}",
            '{"files": {}}',
            '{"files": ["bad"]}',
            '{"files": [{"path": "a.rb"}]}',
            '{"files": [{"path": "a.rb", "offenses": [{"message": "x"}]}]}',
        ],
    )
    def test_rejects_wrong_shape(self, payload):
        with pytest.raises(ToolParserError):
            parse_rubocop(payload, Path("."))


class TestParseCargo:
    def test_extracts_compiler_messages(self):
        lines = [
            json.dumps(
                {
                    "reason": "compiler-message",
                    "message": {
                        "spans": [{"file_name": "src/main.rs", "line_start": 42}],
                        "rendered": "warning: unused variable\n  --> src/main.rs:42:5\n",
                    },
                }
            ),
            json.dumps({"reason": "build-script-executed"}),
        ]
        entries = parse_cargo("\n".join(lines), Path("."))
        assert len(entries) == 1
        assert entries[0]["file"] == "src/main.rs"
        assert entries[0]["line"] == 42
        assert "unused variable" in entries[0]["message"]

    def test_skips_non_compiler_messages(self):
        line = json.dumps({"reason": "build-finished", "success": True})
        assert parse_cargo(line, Path(".")) == []

    def test_empty_output(self):
        assert parse_cargo("", Path(".")) == []

    def test_accepts_spanless_summary_message(self):
        line = json.dumps(
            {
                "reason": "compiler-message",
                "message": {"rendered": "1 warning emitted", "spans": []},
            }
        )
        assert parse_cargo(line, Path(".")) == []

    @pytest.mark.parametrize(
        "payload",
        [
            "not json",
            json.dumps({"unexpected": True}),
            json.dumps({"reason": "compiler-message", "message": {}}),
            json.dumps(
                {
                    "reason": "compiler-message",
                    "message": {"rendered": "warning", "spans": [{}]},
                }
            ),
        ],
    )
    def test_rejects_wrong_shape(self, payload):
        with pytest.raises(ToolParserError):
            parse_cargo(payload, Path("."))


class TestParseEslint:
    def test_extracts_messages(self):
        payload = [
            {"filePath": "src/app.ts", "messages": [{"line": 3, "message": "x"}]},
            {"filePath": "src/clean.ts", "messages": []},
        ]
        assert parse_eslint(json.dumps(payload), Path(".")) == [
            {"file": "src/app.ts", "line": 3, "message": "x"}
        ]

    def test_rejects_rows_with_non_numeric_line(self):
        payload = [
            {"filePath": "src/app.ts", "messages": [{"line": "oops", "message": "x"}]}
        ]
        with pytest.raises(ToolParserError):
            parse_eslint(json.dumps(payload), Path("."))

    def test_invalid_json(self):
        with pytest.raises(ToolParserError):
            parse_eslint("not json", Path("."))

    @pytest.mark.parametrize(
        "payload",
        [
            "{}",
            "[1]",
            '[{"filePath": "a.ts"}]',
            '[{"filePath": "a.ts", "messages": {}}]',
            '[{"filePath": "a.ts", "messages": [{"message": "x"}]}]',
        ],
    )
    def test_rejects_wrong_shape(self, payload):
        with pytest.raises(ToolParserError):
            parse_eslint(payload, Path("."))


class TestParseKtlint:
    def test_extracts_errors_with_rule_detail(self):
        payload = [
            {
                "file": "src/main/Foo.kt",
                "errors": [
                    {
                        "line": 10,
                        "column": 5,
                        "message": "Newline expected",
                        "rule": "standard:class-signature",
                    }
                ],
            }
        ]
        entries = parse_ktlint(json.dumps(payload), Path("."))
        assert entries == [
            {
                "file": "src/main/Foo.kt",
                "line": 10,
                "message": "Newline expected",
                "id": "ktlint_violation::standard:class-signature::" + __import__("hashlib").sha1("Newline expected".encode()).hexdigest()[:8],
                "detail": {"rule": "standard:class-signature", "column": 5},
            }
        ]

    def test_handles_multiple_files_and_errors(self):
        payload = [
            {
                "file": "a.kt",
                "errors": [{"line": 1, "column": 1, "message": "m1", "rule": "r1"}],
            },
            {
                "file": "b.kt",
                "errors": [
                    {"line": 2, "column": 1, "message": "m2", "rule": "r2"},
                    {"line": 3, "column": 2, "message": "m3", "rule": "r3"},
                ],
            },
        ]
        entries = parse_ktlint(json.dumps(payload), Path("."))
        assert len(entries) == 3
        assert entries[0]["file"] == "a.kt"
        assert entries[1]["file"] == "b.kt" and entries[1]["line"] == 2
        assert entries[2]["line"] == 3
        assert entries[2]["detail"]["column"] == 2
        assert len({entry["id"] for entry in entries}) == 3

    def test_file_with_no_errors_yields_nothing(self):
        payload = [{"file": "clean.kt", "errors": []}]
        assert parse_ktlint(json.dumps(payload), Path(".")) == []

    def test_empty_array(self):
        assert parse_ktlint("[]", Path(".")) == []

    def test_invalid_json(self):
        with pytest.raises(ToolParserError):
            parse_ktlint("not json", Path("."))


def test_parser_module_has_no_shadowed_definitions():
    """A second ``def`` of the same name silently wins over the first.

    A merge that keeps both sides of a conflict — rather than resolving it —
    leaves the stale definition bound last, so the parser the tests and tool
    specs expect is never the one that runs.
    """
    import ast
    import inspect

    from amussis.languages._framework.generic_parts import parsers

    tree = ast.parse(inspect.getsource(parsers))
    names = [node.name for node in tree.body if isinstance(node, ast.FunctionDef)]
    shadowed = sorted({name for name in names if names.count(name) > 1})
    assert shadowed == []


class TestParsePhpstan:
    def test_extracts_messages(self):
        data = {
            "totals": {"errors": 2},
            "files": {
                "/app/src/Foo.php": {
                    "messages": [
                        {"message": "Call to undefined method Bar::baz().", "line": 10},
                        {"message": "Variable $x might not be defined.", "line": 25},
                    ]
                },
                "/app/src/Bar.php": {
                    "messages": [
                        {"message": "Parameter #1 expects int, string given.", "line": 5},
                    ]
                },
            },
        }
        entries = parse_phpstan(json.dumps(data), Path("."))
        assert len(entries) == 3
        assert entries[0] == {
            "file": "/app/src/Foo.php",
            "line": 10,
            "message": "Call to undefined method Bar::baz().",
        }
        assert entries[2] == {
            "file": "/app/src/Bar.php",
            "line": 5,
            "message": "Parameter #1 expects int, string given.",
        }

    def test_empty_files(self):
        assert parse_phpstan(json.dumps({"files": {}}), Path(".")) == []

    def test_empty_messages_list(self):
        data = {"files": {"/app/src/Foo.php": {"messages": []}}}
        assert parse_phpstan(json.dumps(data), Path(".")) == []

    def test_rejects_non_dict_messages(self):
        data = {
            "files": {
                "/app/src/Foo.php": {
                    "messages": [
                        "unexpected string",
                        {"message": "Real error", "line": 7},
                    ]
                }
            }
        }
        with pytest.raises(ToolParserError):
            parse_phpstan(json.dumps(data), Path("."))

    def test_rejects_non_dict_file_values(self):
        data = {"files": {"/app/src/Foo.php": "not a dict"}}
        with pytest.raises(ToolParserError):
            parse_phpstan(json.dumps(data), Path("."))

    def test_invalid_json(self):
        with pytest.raises(ToolParserError):
            parse_phpstan("not json", Path("."))

    @pytest.mark.parametrize(
        "payload",
        [
            "[1, 2, 3]",
            "{}",
            '{"files": []}',
            '{"files": {"a.php": {"messages": {}}}}',
            '{"files": {"a.php": {"messages": [{"message": "x"}]}}}',
        ],
    )
    def test_rejects_wrong_shape(self, payload):
        with pytest.raises(ToolParserError):
            parse_phpstan(payload, Path("."))


class TestParseCredo:
    def test_extracts_issues_with_category_and_check(self):
        data = {
            "issues": [
                {
                    "filename": "lib/app.ex",
                    "line_no": 12,
                    "message": "TODO found",
                    "category": "readability",
                    "check": "Credo.Check.Design.AliasUsage",
                }
            ]
        }
        assert parse_credo(json.dumps(data), Path(".")) == [
            {
                "file": "lib/app.ex",
                "line": 12,
                "message": "[readability] TODO found (Credo.Check.Design.AliasUsage)",
            }
        ]

    def test_empty_issues(self):
        assert parse_credo(json.dumps({"issues": []}), Path(".")) == []

    @pytest.mark.parametrize(
        "payload",
        [
            "[]",
            "{}",
            '{"issues": {}}',
            '{"issues": ["bad"]}',
            '{"issues": [{"filename": "a.ex", "message": "x"}]}',
            '{"issues": [{"filename": "a.ex", "line_no": 1}]}',
        ],
    )
    def test_rejects_wrong_shape(self, payload):
        with pytest.raises(ToolParserError):
            parse_credo(payload, Path("."))


class TestParseNextLint:
    def test_empty_array_is_valid(self):
        entries, meta = parse_next_lint("[]", Path("."))
        assert entries == []
        assert meta == {"potential": 0}

    @pytest.mark.parametrize(
        "payload",
        [
            "[1]",
            '[{"filePath": "a.js"}]',
            '[{"filePath": "a.js", "messages": {}}]',
            '[{"filePath": "a.js", "messages": ["bad"]}]',
        ],
    )
    def test_rejects_wrong_shape(self, payload):
        with pytest.raises(ToolParserError):
            parse_next_lint(payload, Path("."))


class TestMakeToolPhase:
    def test_missing_tool_returns_no_issues(self):
        phase = make_tool_phase("test", "nonexistent_tool_xyz_123", "gnu", "test_id", 2)
        with patch("amussis.languages._framework.generic_parts.tool_runner.run_bounded", side_effect=FileNotFoundError):
            issues, signals = phase.run(Path("."), None)
        assert issues == []
        assert signals == {}

    def test_timeout_returns_no_issues(self):
        phase = make_tool_phase("test", "sleep 999", "gnu", "test_id", 2)
        with patch("amussis.languages._framework.generic_parts.tool_runner.run_bounded", side_effect=subprocess.TimeoutExpired("cmd", 120)):
            issues, signals = phase.run(Path("."), None)
        assert issues == []
        assert signals == {}

    def test_missing_tool_records_coverage_degradation(self):
        phase = make_tool_phase("test", "nonexistent_tool_xyz_123", "gnu", "test_id", 2)
        lang = SimpleNamespace(detector_coverage={}, coverage_warnings=[])
        with patch("amussis.languages._framework.generic_parts.tool_runner.run_bounded", side_effect=FileNotFoundError):
            issues, signals = phase.run(Path("."), lang)
        assert issues == []
        assert signals == {}
        assert lang.detector_coverage["test_id"]["status"] == "reduced"
        assert lang.detector_coverage["test_id"]["reason"] == "tool_not_found"

    def test_gnu_output_produces_issues(self):
        phase = make_tool_phase(
            "test", "/bin/true", "gnu", "test_lint", 2,
            accepted_exit_codes=(1,),
            file_finder=lambda _path: ["src/foo.go", "src/bar.go"],
        )
        mock_result = subprocess.CompletedProcess(
            args="fake",
            returncode=1,
            stdout="src/foo.go:10: something wrong\nsrc/bar.go:20: another issue\n",
            stderr="",
        )
        with patch("amussis.languages._framework.generic_parts.tool_runner.run_bounded", return_value=mock_result):
            issues, signals = phase.run(Path("."), None)
        assert len(issues) == 2
        assert signals == {"test_lint": 2}
        assert issues[0]["detector"] == "test_lint"
        assert issues[0]["summary"] == "something wrong"

    def test_empty_output_returns_empty(self):
        phase = make_tool_phase(
            "test", "/bin/true", "gnu", "test_id", 2,
            file_finder=lambda _path: ["src/a.go"],
        )
        mock_result = subprocess.CompletedProcess(
            args="fake", returncode=0, stdout="", stderr=""
        )
        with patch("amussis.languages._framework.generic_parts.tool_runner.run_bounded", return_value=mock_result):
            issues, signals = phase.run(Path("."), None)
        assert issues == []
        assert signals == {"test_id": 1}

    def test_run_tool_parser_exception_returns_error(self, tmp_path):
        mock_result = subprocess.CompletedProcess(
            args="fake",
            returncode=1,
            stdout="bad payload\n",
            stderr="",
        )

        def _raising_parser(_output: str, _scan_path: Path) -> list[dict]:
            raise ValueError("bad parser row")

        result = run_tool_result(
            "/bin/true",
            tmp_path,
            _raising_parser,
            run_subprocess=lambda *_a, **_k: mock_result,
        )
        assert result.status == "error"
        assert result.error_kind == "parser_exception"
        assert result.entries == []

    def test_run_tool_result_distinguishes_empty_vs_error(self, tmp_path):
        clean = subprocess.CompletedProcess(args="fake", returncode=0, stdout="", stderr="")
        empty_result = run_tool_result(
            "/bin/true",
            tmp_path,
            parse_gnu,
            run_subprocess=lambda *_a, **_k: clean,
        )
        assert empty_result.status == "empty"
        assert empty_result.error_kind is None

        failed = subprocess.CompletedProcess(args="fake", returncode=2, stdout="", stderr="")
        failed_result = run_tool_result(
            "/bin/true",
            tmp_path,
            parse_gnu,
            run_subprocess=lambda *_a, **_k: failed,
        )
        assert failed_result.status == "error"
        assert failed_result.error_kind == "tool_failed_no_output"

    def test_run_tool_result_nonzero_unparsed_output_is_error(self, tmp_path):
        failed = subprocess.CompletedProcess(
            args="fake",
            returncode=2,
            stdout="unexpected output\n",
            stderr="",
        )
        failed_result = run_tool_result(
            "/bin/true",
            tmp_path,
            parse_gnu,
            run_subprocess=lambda *_a, **_k: failed,
        )
        assert failed_result.status == "error"
        assert failed_result.error_kind == "tool_failed_unparsed_output"

    def test_run_tool_result_parser_decode_error_is_error(self, tmp_path):
        failed = subprocess.CompletedProcess(
            args="fake",
            returncode=0,
            stdout="{bad-json",
            stderr="",
        )
        failed_result = run_tool_result(
            "/bin/true",
            tmp_path,
            parse_json,
            run_subprocess=lambda *_a, **_k: failed,
        )
        assert failed_result.status == "error"
        assert failed_result.error_kind == "parser_error"

    def test_run_tool_result_parses_stdout_ignoring_stderr_preamble(self, tmp_path):
        """stdout JSON should parse successfully even when stderr has non-JSON diagnostics."""
        valid_json = json.dumps([{"file": "a.php", "line": 1, "message": "err"}])
        result_with_stderr_noise = subprocess.CompletedProcess(
            args="fake",
            returncode=1,
            stdout=valid_json,
            stderr="Note: Using configuration file /app/phpstan.neon.dist.\n",
        )
        result = run_tool_result(
            "/bin/true",
            tmp_path,
            parse_json,
            run_subprocess=lambda *_a, **_k: result_with_stderr_noise,
            accepted_exit_codes=(1,),
        )
        assert result.status == "ok"
        assert len(result.entries) == 1

    def test_run_tool_result_error_preview_uses_combined_output(self, tmp_path):
        """Error preview in tool_failed_unparsed_output message includes both stdout and stderr."""
        result_bad = subprocess.CompletedProcess(
            args="fake",
            returncode=2,
            stdout="unexpected output\n",
            stderr="Note: some diagnostic from stderr\n",
        )
        result = run_tool_result(
            "/bin/true",
            tmp_path,
            parse_gnu,
            run_subprocess=lambda *_a, **_k: result_bad,
        )
        assert result.status == "error"
        assert result.error_kind == "tool_failed_unparsed_output"
        assert result.message is not None
        assert "unexpected output" in result.message
        assert "diagnostic from stderr" in result.message

    def test_resolve_command_argv_plain_command_does_not_shell_fallback(self):
        argv = resolve_command_argv("nonexistent_tool_xyz_123 --version")
        assert argv == ["nonexistent_tool_xyz_123", "--version"]

    def test_resolve_command_argv_shell_meta_uses_platform_shell(self):
        argv = resolve_command_argv("echo ok | cat")
        if os.name == "nt":
            assert argv == ["cmd.exe", "/d", "/s", "/c", "echo ok | cat"]
        else:
            assert argv == ["/bin/sh", "-c", "echo ok | cat"]


    def test_resolve_command_argv_windows_backslash_path_preserved(self):
        with patch("amussis.languages._framework.generic_parts.tool_runner.os.name", "nt"):
            argv = resolve_command_argv(r"C:\Tools\tool.exe --flag", scan_root=".")
        assert argv == [r"C:\Tools\tool.exe", "--flag"]

    def test_resolve_command_argv_windows_quoted_path_unquotes_executable(self):
        with patch("amussis.languages._framework.generic_parts.tool_runner.os.name", "nt"):
            argv = resolve_command_argv('"C:\\Program Files\\Tool\\tool.exe" --flag', scan_root=".")
        assert argv == [r"C:\Program Files\Tool\tool.exe", "--flag"]

    def test_resolve_command_argv_windows_resolves_shim_via_which(self):
        """Bare ``npx`` resolves to the shim path on Windows (#714)."""
        with (
            patch("amussis.languages._framework.generic_parts.tool_runner.os.name", "nt"),
            patch(
                "amussis.languages._framework.generic_parts.tool_runner.resolve_tool_path",
                return_value=r"C:\Program Files\nodejs\npx.CMD",
            ),
        ):
            argv = resolve_command_argv("npx eslint . --format json")
        assert argv[0] == r"C:\Program Files\nodejs\npx.CMD"
        assert argv[1:] == ["eslint", ".", "--format", "json"]

    def test_run_tool_result_wraps_cmd_shim_on_windows(self, tmp_path):
        """A resolved .CMD shim reaches the runner as one raw cmd.exe string.

        Fail-pre: run_tool_result executed the resolved shim bare
        (WinError 193 on Windows) even though resolve_command_argv
        itself is platform-pure. The runner double captures the exact
        spawn object; POSIX passthrough is pinned in base tests.
        """
        captured: dict[str, object] = {}

        def _fake_runner(argv, **kwargs):
            captured["argv"] = argv
            return SimpleNamespace(stdout="ok", stderr="", returncode=0)

        from amussis.languages._framework.generic_parts.tool_runner import (
            run_tool_result,
        )

        with (
            patch("amussis.base.exec_resolution.os.name", "nt"),
            patch(
                "amussis.languages._framework.generic_parts.tool_runner.resolve_tool_path",
                return_value=r"C:\Program Files\nodejs\npx.CMD",
            ),
        ):
            result = run_tool_result(
                "npx eslint .",
                tmp_path,
                lambda _out, _path: [{"file": "a.ts"}],
                run_subprocess=_fake_runner,
            )
        assert result.status == "ok"
        spawn = captured["argv"]
        assert isinstance(spawn, str)
        assert spawn.startswith('cmd.exe /d /s /c "')
        assert '"C:\\Program Files\\nodejs\\npx.CMD"' in spawn  # type: ignore[operator]

    def test_resolve_command_argv_windows_keeps_bare_name_when_unresolvable(self):
        with (
            patch("amussis.languages._framework.generic_parts.tool_runner.os.name", "nt"),
            patch(
                "amussis.languages._framework.generic_parts.tool_runner.resolve_tool_path",
                return_value=None,
            ),
        ):
            argv = resolve_command_argv("nonexistent_tool_xyz_123 --version")
        assert argv == ["nonexistent_tool_xyz_123", "--version"]


class TestToolSpecNormalization:
    def test_missing_fix_cmd_normalizes_to_none(self):
        normalized = normalize_tool_specs(
            [{"label": "lint", "cmd": "echo ok", "fmt": "gnu", "id": "lint_id", "tier": 2}],
            supported_formats={"gnu"},
        )
        assert normalized[0]["fix_cmd"] is None
        assert normalized[0]["target_files"] is False
        assert normalized[0]["accepted_exit_codes"] == ()
        assert normalized[0]["fix_target_files"] is False

    def test_target_files_and_accepted_exit_codes_normalize(self):
        normalized = normalize_tool_specs(
            [{
                "label": "lint", "cmd": "lint", "fmt": "gnu",
                "id": "lint_id", "tier": 2,
                "target_files": True,
                "accepted_exit_codes": [0, 1, 2, 3],
                "fix_cmd": "lint --fix",
                "fix_target_files": True,
            }],
            supported_formats={"gnu"},
        )
        assert normalized[0]["target_files"] is True
        assert normalized[0]["accepted_exit_codes"] == (0, 1, 2, 3)
        assert normalized[0]["fix_target_files"] is True

    @pytest.mark.parametrize(
        "extra",
        [
            {"target_files": "yes"},
            {"fix_target_files": 1},
            {"fix_target_files": True},
            {"accepted_exit_codes": [True]},
            {"accepted_exit_codes": "1"},
            {"accepted_exit_codes": [1, "2"]},
        ],
    )
    def test_invalid_target_file_contract_raises(self, extra):
        raw = {
            "label": "lint", "cmd": "lint", "fmt": "gnu",
            "id": "lint_id", "tier": 2, **extra,
        }
        with pytest.raises(ValueError):
            normalize_tool_specs([raw], supported_formats={"gnu"})


@pytest.mark.usefixtures("clean_generic_registry")
class TestGenericLang:
    def test_registers_and_resolves(self):
        from amussis.languages._framework.registry import state as registry_state
        from amussis.languages._framework.base.types import LangConfig

        cfg = generic_lang(
            name="test_generic_lang_1",
            extensions=[".test1"],
            tools=[
                {"label": "test tool", "cmd": "echo ok", "fmt": "gnu", "id": "test_tool", "tier": 2}
            ],
        )
        assert isinstance(cfg, LangConfig)
        assert registry_state.is_registered("test_generic_lang_1")
        assert registry_state.get("test_generic_lang_1") is cfg

    def test_get_lang_returns_instance(self):
        from amussis.languages._framework.base.types import LangConfig
        from amussis.languages._framework.registry.resolution import get_lang

        cfg = generic_lang(
            name="test_generic_lang_2",
            extensions=[".test2"],
            tools=[
                {"label": "test tool", "cmd": "echo ok", "fmt": "gnu", "id": "test_tool_2", "tier": 2}
            ],
        )
        resolved = get_lang("test_generic_lang_2")
        assert resolved is cfg
        assert isinstance(resolved, LangConfig)

    def test_integration_depth_set(self):
        cfg = generic_lang(
            name="test_generic_lang_3",
            extensions=[".test3"],
            tools=[
                {"label": "t", "cmd": "echo", "fmt": "gnu", "id": "t_id", "tier": 2}
            ],
            depth="minimal",
        )
        assert cfg.integration_depth == "minimal"

    def test_treesitter_does_not_promote_minimal_depth(self, monkeypatch):
        from amussis.languages._framework.generic_support import core as generic_core
        from amussis.languages._framework.generic_support.registration import (
            _resolve_generic_extractors,
        )
        from amussis.languages._framework.registry import state as registry_state

        def report_treesitter(**kwargs):
            file_finder, extract_fn, dep_graph_fn, _has_ts, ts_spec = (
                _resolve_generic_extractors(**kwargs)
            )
            return file_finder, extract_fn, dep_graph_fn, True, ts_spec

        monkeypatch.setattr(
            generic_core, "_resolve_generic_extractors", report_treesitter
        )

        name = "test_generic_lang_ts_minimal"
        cfg = generic_lang(
            name=name,
            extensions=[".tsm"],
            tools=[
                {"label": "t", "cmd": "echo", "fmt": "gnu", "id": "tsm_id", "tier": 2}
            ],
            depth="minimal",
        )

        registered = registry_state.get(name)
        assert registered is cfg
        assert registered.integration_depth == "minimal"

    def test_deep_surface_options_do_not_promote_minimal_depth(self):
        from amussis.languages._framework.base.types import DetectorPhase

        custom = generic_lang(
            name="test_generic_lang_custom_minimal",
            extensions=[".csm"],
            tools=[
                {"label": "t", "cmd": "echo", "fmt": "gnu", "id": "csm_id", "tier": 2}
            ],
            depth="minimal",
            custom_phases=[
                DetectorPhase("Probe smells", lambda _path, _lang: ([], {}))
            ],
        )
        framed = generic_lang(
            name="test_generic_lang_frameworks_minimal",
            extensions=[".fsm"],
            tools=[
                {"label": "t", "cmd": "echo", "fmt": "gnu", "id": "fsm_id", "tier": 2}
            ],
            depth="minimal",
            frameworks=True,
        )
        graphed = generic_lang(
            name="test_generic_lang_depgraph_minimal",
            extensions=[".gsm"],
            tools=[
                {"label": "t", "cmd": "echo", "fmt": "gnu", "id": "gsm_id", "tier": 2}
            ],
            depth="minimal",
            dep_graph_builder=lambda _path, _files: {},
        )

        assert custom.integration_depth == "minimal"
        assert framed.integration_depth == "minimal"
        assert graphed.integration_depth == "minimal"

    def test_generic_detect_command_accepts_argparse_namespace(self, tmp_path: Path):
        seen: dict[str, object] = {}

        def fake_run(cmd, **kwargs):
            seen["cmd"] = cmd
            seen["cwd"] = kwargs.get("cwd")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        detect = make_detect_fn("echo ok", parse_gnu, run_subprocess=fake_run)
        large_payload = "x" * 10_000
        result = detect(SimpleNamespace(path=str(tmp_path), config_repr=large_payload))

        assert result == []
        assert seen["cwd"] == str(tmp_path)
        assert "Namespace" not in str(seen["cwd"])

    def test_rejects_missing_tool_fields(self):
        with pytest.raises(ValueError, match="tools\\[0\\]\\.cmd"):
            generic_lang(
                name="test_generic_lang_missing_cmd",
                extensions=[".x"],
                tools=[
                    {
                        "label": "xlint",
                        "fmt": "gnu",
                        "id": "xlint_missing_cmd",
                        "tier": 2,
                    }
                ],
            )

    def test_rejects_unknown_tool_format(self):
        with pytest.raises(ValueError, match="unsupported"):
            generic_lang(
                name="test_generic_lang_bad_fmt",
                extensions=[".x"],
                tools=[
                    {
                        "label": "xlint",
                        "cmd": "echo ok",
                        "fmt": "unknown_format",
                        "id": "xlint_bad_fmt",
                        "tier": 2,
                    }
                ],
            )

    def test_rejects_non_integer_tier(self):
        with pytest.raises(ValueError, match="tier must be an integer"):
            generic_lang(
                name="test_generic_lang_bad_tier",
                extensions=[".x"],
                tools=[
                    {
                        "label": "xlint",
                        "cmd": "echo ok",
                        "fmt": "gnu",
                        "id": "xlint_bad_tier",
                        "tier": "2",
                    }
                ],
            )


class TestStubs:
    def test_file_finder_returns_only_files_with_the_requested_extension(
        self, tmp_path
    ):
        """A finder built for one extension must not pick up the others.

        The finder is what every generic language plugin scans with; if it
        filtered wrongly (or returned nothing) the language would silently
        report zero findings.
        """
        (tmp_path / "main.go").write_text("package main")
        (tmp_path / "sub").mkdir()
        (tmp_path / "sub" / "util.go").write_text("package main")
        (tmp_path / "test.py").write_text("pass")
        (tmp_path / "notes.md").write_text("# notes")

        result = make_file_finder([".go"])(tmp_path)

        assert {Path(p).name for p in result} == {"main.go", "util.go"}

    def test_file_finder_honours_exclusions(self, tmp_path) -> None:
        (tmp_path / "main.go").write_text("package main")
        (tmp_path / "vendor").mkdir()
        (tmp_path / "vendor" / "dep.go").write_text("package dep")

        result = make_file_finder([".go"], exclusions=["vendor"])(tmp_path)

        assert {Path(p).name for p in result} == {"main.go"}


@pytest.mark.usefixtures("clean_generic_registry")
class TestLangsCommand:
    def test_all_builtin_langs_discoverable(self):
        """All full plugins and generic plugins should be available."""
        from amussis.languages import available_langs

        names = available_langs()
        for full_lang in [
            "python",
            "typescript",
            "csharp",
            "dart",
            "gdscript",
            "go",
            "rust",
        ]:
            assert full_lang in names, f"{full_lang} not found in {names}"
        for generic_lang_name in ["ruby", "java", "kotlin"]:
            assert generic_lang_name in names, f"{generic_lang_name} not found in {names}"
        assert len(names) > 10, f"Expected >10 languages, got {len(names)}: {names}"

    def test_langs_hides_shared_phases_from_tool_list(self):
        from amussis.app.commands.langs import _get_tool_labels

        cfg = generic_lang(
            name="test_langs_hide_1",
            extensions=[".x"],
            tools=[{"label": "xlint", "cmd": "echo", "fmt": "gnu", "id": "xlint_id", "tier": 2}],
        )
        labels = _get_tool_labels(cfg)
        assert "xlint" in labels
        assert "Security" not in labels
        assert "Subjective review" not in labels
        assert "Boilerplate duplication" not in labels
        assert "Duplicates" not in labels

    def test_langs_shows_auto_fix_suffix(self):
        from amussis.app.commands.langs import _get_tool_labels

        cfg = generic_lang(
            name="test_langs_fix_1",
            extensions=[".x"],
            tools=[{
                "label": "xlint", "cmd": "echo", "fmt": "gnu",
                "id": "xlint_fix_id", "tier": 2, "fix_cmd": "xlint --fix",
            }],
        )
        labels = _get_tool_labels(cfg)
        assert "(auto-fix)" in labels

    def test_langs_no_auto_fix_suffix_without_fixers(self):
        from amussis.app.commands.langs import _get_tool_labels

        cfg = generic_lang(
            name="test_langs_nofix_1",
            extensions=[".x"],
            tools=[{"label": "xlint", "cmd": "echo", "fmt": "gnu", "id": "xlint_nofix_id", "tier": 2}],
        )
        labels = _get_tool_labels(cfg)
        assert "(auto-fix)" not in labels


class TestJavaPmdCommand:
    def test_java_pmd_command_defaults_to_single_main_thread(self):
        from amussis.languages.java import PMD_COMMAND

        assert "--threads 0" in PMD_COMMAND

    def test_java_pmd_thread_arg_accepts_pmd_core_relative_values(self):
        from amussis.languages.java import _pmd_threads_arg

        assert _pmd_threads_arg("2") == "--threads 2"
        assert _pmd_threads_arg("0.5C") == "--threads 0.5C"

    def test_java_pmd_thread_arg_falls_back_for_invalid_values(self):
        from amussis.languages.java import _pmd_threads_arg

        assert _pmd_threads_arg("$(rm -rf /)") == "--threads 0"


@pytest.mark.usefixtures("clean_generic_registry")
class TestDynamicRegistration:
    def test_register_detector_adds_to_detectors_dict(self):
        from amussis.base.registry import (
            DETECTORS,
            DetectorMeta,
            register_detector,
            unregister_detector,
        )

        name = "_test_reg_det_1"
        register_detector(DetectorMeta(
            name=name, display="test", dimension="Code quality",
            action_type="manual_fix", guidance="test guidance",
        ))
        assert name in DETECTORS
        assert DETECTORS[name].display == "test"
        unregister_detector(name)

    def test_register_detector_appends_to_display_order(self):
        from amussis.base.registry import (
            _DISPLAY_ORDER,
            DetectorMeta,
            register_detector,
            unregister_detector,
        )

        name = "_test_reg_det_2"
        register_detector(DetectorMeta(
            name=name, display="test", dimension="Code quality",
            action_type="manual_fix", guidance="test",
        ))
        assert name in _DISPLAY_ORDER
        unregister_detector(name)

    def test_register_scoring_policy_rebuilds_dimensions(self):
        from amussis.engine._scoring.policy.core import (
            DETECTOR_SCORING_POLICIES,
            DIMENSIONS,
            FILE_BASED_DETECTORS,
            DetectorScoringPolicy,
            register_scoring_policy,
            unregister_scoring_policy,
        )
        name = "_test_reg_pol_1"
        register_scoring_policy(DetectorScoringPolicy(
            detector=name, dimension="Code quality", tier=3, file_based=True,
        ))
        assert name in FILE_BASED_DETECTORS
        cq = next(d for d in DIMENSIONS if d.name == "Code quality")
        assert name in cq.detectors
        assert unregister_scoring_policy(name)
        assert name not in DETECTOR_SCORING_POLICIES
        assert name not in FILE_BASED_DETECTORS
        cq = next(d for d in DIMENSIONS if d.name == "Code quality")
        assert name not in cq.detectors

    def test_register_detector_derives_scoring_policy_from_meta(self):
        """A registered detector gets its scoring policy derived by callback.

        This is the inverted seam: the framework (L2) publishes tier and
        file_based on DetectorMeta and the policy table (L4) derives the
        policy, so no upward import is needed for the policy to exist.
        """
        from amussis.base.registry import (
            DetectorMeta,
            register_detector,
            unregister_detector,
        )
        from amussis.engine._scoring.policy.core import (
            DETECTOR_SCORING_POLICIES,
            DIMENSIONS,
            FILE_BASED_DETECTORS,
        )

        name = "_test_meta_policy_1"
        register_detector(DetectorMeta(
            name=name, display="probe", dimension="Code quality",
            action_type="manual_fix", guidance="probe", tier=3,
            file_based=True,
        ))
        try:
            policy = DETECTOR_SCORING_POLICIES[name]
            assert policy.tier == 3
            assert policy.dimension == "Code quality"
            assert policy.file_based is True
            assert name in FILE_BASED_DETECTORS
            cq = next(d for d in DIMENSIONS if d.name == "Code quality")
            assert name in cq.detectors
        finally:
            unregister_detector(name)
        assert name not in DETECTOR_SCORING_POLICIES

    def test_cold_generic_registration_materializes_policy(self):
        """Cold interpreter: register a tool before policy.core ever loads.

        The cli bootstrap imports policy.core, whose import-time sync must
        backfill the derived policy from the live registry -- and the reset
        base must stay catalog-only, so a later reset drops the probe
        instead of resurrecting it as a phantom. Runs in a subprocess
        because the parent process already has policy.core loaded.
        """
        code = (
            "from amussis.languages._framework.generic_support.registration "
            "import _register_generic_tool_specs\n"
            "_register_generic_tool_specs([{"
            "'id': '_cold_probe_reg', 'label': 'Cold probe', 'tier': 3,"
            " 'fix_cmd': None, 'cmd': 'x', 'fmt': 'y'}])\n"
            "import amussis.cli\n"
            "import amussis.engine._scoring.policy.core as pc\n"
            "from amussis.base.registry import DETECTORS\n"
            "policy = pc.DETECTOR_SCORING_POLICIES['_cold_probe_reg']\n"
            "assert policy.tier == 3 and policy.file_based is True, policy\n"
            "assert '_cold_probe_reg' not in pc._BASE_DETECTOR_SCORING_POLICIES\n"
            "from amussis.languages._framework.registry.discovery "
            "import reset_runtime_state\n"
            "reset_runtime_state()\n"
            "assert '_cold_probe_reg' not in DETECTORS\n"
            "assert '_cold_probe_reg' not in pc.DETECTOR_SCORING_POLICIES\n"
            "assert len(DETECTORS) == 51, len(DETECTORS)\n"
            "assert len(pc.DETECTOR_SCORING_POLICIES) == 51, "
            "len(pc.DETECTOR_SCORING_POLICIES)\n"
        )
        from amussis.tests._hermetic_state import child_sandbox_env

        result = subprocess.run(
            [os.sys.executable, "-c", code],
            capture_output=True, text=True, timeout=120,
            env={**os.environ, **child_sandbox_env()},
        )
        assert result.returncode == 0, result.stdout + result.stderr

    def test_register_detector_auto_refreshes_narrative(self):
        """register_detector should auto-refresh DETECTOR_TOOLS via callback."""
        from amussis.base.registry import (
            DetectorMeta,
            register_detector,
            unregister_detector,
        )
        from amussis.intelligence.narrative._constants import DETECTOR_TOOLS

        name = "_test_auto_refresh_1"
        register_detector(DetectorMeta(
            name=name, display="test", dimension="Code quality",
            action_type="manual_fix", guidance="auto refresh test",
        ))
        assert name in DETECTOR_TOOLS
        assert DETECTOR_TOOLS[name]["guidance"] == "auto refresh test"
        unregister_detector(name)


def test_tool_phase_drops_findings_in_excluded_paths(monkeypatch, tmp_path):
    """External linters read their own config, so excluded paths must be filtered."""
    import subprocess

    from amussis.base.discovery import source as source_mod
    from amussis.languages._framework.generic_parts import (
        tool_exclusions as tool_exclusions_mod,
    )
    from amussis.languages._framework.generic_parts import (
        tool_factories as tool_factories_mod,
    )
    from amussis.languages._framework.generic_parts import (
        tool_runner as tool_runner_mod,
    )

    output = "\n".join(
        [
            "vendor/dep/thing.luau:1:1: warning[x]: vendored noise",
            "src/Real.luau:2:1: warning[x]: a real finding",
        ]
    )

    def fake_run(argv, **_kwargs):
        return subprocess.CompletedProcess(argv, 0, stdout=output, stderr="")

    monkeypatch.setattr(tool_runner_mod, "run_bounded", fake_run)
    monkeypatch.setattr(tool_exclusions_mod, "get_exclusions", lambda: ("vendor",))
    monkeypatch.setattr(source_mod, "get_exclusions", lambda **_: ("vendor",))

    phase = tool_factories_mod.make_tool_phase("lint", "/bin/true .", "gnu", "lint_id", 2)
    issues, _potential = phase.run(tmp_path, SimpleNamespace())

    files = {issue["file"] for issue in issues}
    assert files == {"src/Real.luau"}
