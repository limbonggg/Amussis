"""Fail-closed parsing for generic GNU and air tool output."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis.languages._framework.generic_parts import tool_runner as tool_runner_mod
from amussis.languages._framework.generic_parts.parsers import (
    ToolParserError,
    parse_air,
    parse_credo,
    parse_eslint,
    parse_golangci,
    parse_gnu,
    parse_json,
    parse_phpstan,
    parse_rubocop,
)
from amussis.languages._framework.generic_parts.tool_factories import make_tool_phase
from amussis.languages._framework.generic_parts.tool_runner import run_tool_result


class TestParseGnuFailClosed:
    def test_empty_output_is_clean(self):
        assert parse_gnu("", Path(".")) == []

    def test_banner_only_output_is_clean(self):
        output = (
            "Running checks...\n"
            "[note] done in 0.2s\n"
            "[trace] starting\n"
            "Checked 3 files\n"
            "Done.\n"
        )
        assert parse_gnu(output, Path(".")) == []

    def test_valid_output_parses_entries(self):
        output = (
            "Running checks...\n"
            "src/main.go:42: undefined: foo\n"
            "src/util.go:10:5: unused variable\n"
            "Done.\n"
        )
        entries = parse_gnu(output, Path("."))
        assert entries == [
            {"file": "src/main.go", "line": 42, "message": "undefined: foo"},
            {"file": "src/util.go", "line": 10, "message": "unused variable"},
        ]

    @pytest.mark.parametrize(
        "output",
        [
            "src/main.go:42\n",
            "src/main.go:42:\n",
            "src/main.go:42:   \n",
            "src/main.go:42:5\n",
            "src/main.go:42:5:\n",
            "src/main.go:42:5:   \n",
            "src/main.go:42 warning\n",
        ],
    )
    def test_malformed_diagnostic_shape_fails_closed(self, output):
        with pytest.raises(ToolParserError):
            parse_gnu(output, Path("."))

    @pytest.mark.parametrize(
        "output",
        [
            json.dumps({"file": "src/main.go", "line": 42, "message": "x"}),
            json.dumps([{"file": "src/main.go", "line": 42, "message": "x"}]),
            "[]\n",
            "Note: output format changed\n" + json.dumps({"issues": []}),
        ],
    )
    def test_json_looking_output_fails_closed(self, output):
        with pytest.raises(ToolParserError):
            parse_gnu(output, Path("."))

    def test_valid_entry_keeps_ignoring_other_lines(self):
        output = (
            "src/main.go:42: undefined: foo\n"
            "src/other.go:13:\n"
            '{"unexpected": "shape"}\n'
        )
        entries = parse_gnu(output, Path("."))
        assert entries == [
            {"file": "src/main.go", "line": 42, "message": "undefined: foo"},
        ]


class TestParseAirFailClosed:
    def test_empty_output_is_clean(self):
        assert parse_air("", Path(".")) == []

    def test_banner_only_output_is_clean(self):
        output = (
            "1 file would be reformatted\n"
            "[note] done in 0.2s\n"
            "[trace] starting\n"
            "Some other output\n"
        )
        assert parse_air(output, Path(".")) == []

    def test_valid_output_parses_entries(self):
        output = "Would reformat: R/transform.R\nWould reformat: R/utils.R\n"
        entries = parse_air(output, Path("."))
        assert entries == [
            {
                "file": "R/transform.R",
                "line": 0,
                "message": "needs formatting (air)",
            },
            {
                "file": "R/utils.R",
                "line": 0,
                "message": "needs formatting (air)",
            },
        ]

    @pytest.mark.parametrize(
        "output",
        [
            "Would reformat R/transform.R\n",
            "Would reformat\n",
            "Would reformat:\n",
            "Would reformat:   \n",
        ],
    )
    def test_malformed_reformat_line_fails_closed(self, output):
        with pytest.raises(ToolParserError):
            parse_air(output, Path("."))

    @pytest.mark.parametrize(
        "output",
        [
            json.dumps({"files": []}),
            json.dumps([{"file": "R/transform.R"}]),
            "{}\n",
            "Note: output format changed\n" + json.dumps({"files": []}),
        ],
    )
    def test_json_looking_output_fails_closed(self, output):
        with pytest.raises(ToolParserError):
            parse_air(output, Path("."))

    def test_valid_entry_keeps_ignoring_other_lines(self):
        output = (
            "Would reformat: R/transform.R\n"
            "Would reformat R/utils.R\n"
            '{"unexpected": "shape"}\n'
        )
        entries = parse_air(output, Path("."))
        assert entries == [
            {
                "file": "R/transform.R",
                "line": 0,
                "message": "needs formatting (air)",
            },
        ]


@pytest.mark.parametrize(
    ("parser", "output"),
    [
        (parse_gnu, '{"unexpected": "shape"}'),
        (parse_gnu, "src/main.go:42:\n"),
        (parse_air, '{"unexpected": "shape"}'),
        (parse_air, "Would reformat:   \n"),
    ],
)
def test_fail_closed_output_is_parser_error_on_exit_zero(parser, output, tmp_path):
    result = run_tool_result(
        "/bin/true",
        tmp_path,
        parser,
        run_subprocess=lambda *_a, **_k: subprocess.CompletedProcess(
            "fake", 0, stdout=output, stderr=""
        ),
    )
    assert result.status == "error"
    assert result.error_kind == "parser_error"


@pytest.mark.parametrize(
    ("parser", "output"),
    [
        (parse_eslint, '{"wrong":"shape"}'),
        (parse_golangci, "[]"),
        (parse_golangci, "{}"),
        (parse_json, '{"wrong":"shape"}'),
        (parse_phpstan, "[]"),
        (parse_phpstan, "{}"),
        (parse_credo, "[]"),
        (parse_credo, "{}"),
        (parse_rubocop, "[]"),
        (parse_rubocop, "{}"),
    ],
)
def test_wrong_json_root_shape_fails_closed(parser, output):
    with pytest.raises(ToolParserError):
        parser(output, Path("."))


@pytest.mark.parametrize(
    ("parser", "output"),
    [
        (parse_eslint, "[]"),
        (parse_golangci, '{"Issues": []}'),
        (parse_golangci, '{"Issues": null}'),
        (parse_json, "[]"),
        (parse_phpstan, '{"files": {}}'),
        (parse_credo, '{"issues": []}'),
        (parse_credo, '{"issues": null}'),
        (parse_rubocop, '{"files": []}'),
    ],
)
def test_valid_empty_json_roots_stay_clean(parser, output):
    assert parser(output, Path(".")) == []


def test_eslint_wrong_root_shape_records_parser_error_not_clean(tmp_path, monkeypatch):
    phase = make_tool_phase("ESLint", "/bin/true", "eslint", "eslint_warning", 2)
    lang = SimpleNamespace(detector_coverage={}, coverage_warnings=[])
    fake_run = subprocess.CompletedProcess(
        "eslint", 0, stdout='{"not":"eslint"}', stderr=""
    )
    monkeypatch.setattr(tool_runner_mod, "run_bounded", lambda *_a, **_k: fake_run)

    issues, signals = phase.run(tmp_path, lang)

    assert issues == []
    assert signals == {}
    record = lang.detector_coverage["eslint_warning"]
    assert record["status"] == "reduced"
    assert record["reason"] == "parser_error"
