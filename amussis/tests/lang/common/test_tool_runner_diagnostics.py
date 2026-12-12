"""A tool that produced output we could not parse must say what it printed.

``run_tool_result`` reported ``parser_error`` with only the decode exception
("could not decode JSON output"), so the actionable cause living in the tool's
own output -- a missing config file, an unknown flag, a crashing plugin -- never
reached the user. Measured live: ``amussis --lang javascript detect
eslint_warning`` refused with "eslint parser could not decode JSON output" while
eslint had printed "ESLint couldn't find an eslint.config.* file".
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from amussis.languages._framework.generic_parts.parsers import ToolParserError
from amussis.languages._framework.generic_parts.tool_runner import run_tool_result


def _completed(stdout: str, stderr: str = "", returncode: int = 2):
    return subprocess.CompletedProcess(
        args="/bin/true", returncode=returncode, stdout=stdout, stderr=stderr
    )


def _decode_error_parser(_output: str, _path: Path) -> list[dict]:
    raise ToolParserError("eslint parser could not decode JSON output")


def _raising_parser(_output: str, _path: Path) -> list[dict]:
    raise ValueError("bad parser row")


def test_parser_error_names_the_tool_output(tmp_path):
    result = run_tool_result(
        "npx eslint . --format json",
        tmp_path,
        _decode_error_parser,
        run_subprocess=lambda *_a, **_k: _completed(
            "", "ESLint couldn't find an eslint.config.* file\n", returncode=2
        ),
    )

    assert result.status == "error"
    assert result.error_kind == "parser_error"
    assert "could not decode JSON output" in result.message
    assert "couldn't find an eslint.config" in result.message


def test_parser_exception_names_the_tool_output(tmp_path):
    result = run_tool_result(
        "/bin/true",
        tmp_path,
        _raising_parser,
        run_subprocess=lambda *_a, **_k: _completed(
            "bad payload\n", "", returncode=1
        ),
    )

    assert result.status == "error"
    assert result.error_kind == "parser_exception"
    assert "bad payload" in result.message


def test_the_preview_is_bounded(tmp_path):
    """A long buffer must not be pasted whole into an issue message."""
    noise = "x" * 5000

    result = run_tool_result(
        "/bin/true",
        tmp_path,
        _decode_error_parser,
        run_subprocess=lambda *_a, **_k: _completed(noise, "", returncode=2),
    )

    assert result.message.count("x") < 500
    assert result.message.endswith("...")


def test_no_output_adds_no_preview(tmp_path):
    """A whitespace-only buffer is already covered by the no-output branch."""
    result = run_tool_result(
        "/bin/true",
        tmp_path,
        _decode_error_parser,
        run_subprocess=lambda *_a, **_k: _completed(" \n", "", returncode=2),
    )

    assert result.error_kind == "tool_failed_no_output"


@pytest.mark.parametrize("stdout", ["not JSON", ""])
def test_a_preview_does_not_change_the_status(tmp_path, stdout):
    result = run_tool_result(
        "/bin/true",
        tmp_path,
        _decode_error_parser,
        run_subprocess=lambda *_a, **_k: _completed(stdout, "cause", returncode=2),
    )

    assert result.status == "error"
    assert result.returncode == 2
