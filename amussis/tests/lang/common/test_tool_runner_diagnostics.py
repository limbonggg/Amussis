"""A tool that produced output we could not parse must say what it printed.

``run_tool_result`` reported ``parser_error`` with only the decode exception
("could not decode JSON output"), so the actionable cause living in the tool's
own output -- a missing config file, an unknown flag, a crashing plugin -- never
reached the user. Measured live: ``amussis --lang javascript detect
eslint_warning`` refused with "eslint parser could not decode JSON output" while
eslint had printed "ESLint couldn't find an eslint.config.* file".
"""

from __future__ import annotations

import json
import shlex
import subprocess
import sys
import time
from pathlib import Path

import pytest

from amussis.base.runtime_state import RuntimeContext, runtime_scope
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


def test_explicit_fake_runner_kwargs_are_preserved(tmp_path):
    captured: dict = {}

    def fake_run(args, **kwargs):
        captured.update(kwargs)
        captured["args"] = args
        return _completed('[{"file": "a.py", "line": 1, "message": "bad"}]\n', "", 0)

    result = run_tool_result(
        "/bin/true",
        tmp_path,
        lambda output, _path: json.loads(output),
        run_subprocess=fake_run,
    )

    assert result.status == "ok"
    assert result.entries == [{"file": "a.py", "line": 1, "message": "bad"}]
    assert captured["shell"] is False
    assert captured["cwd"] == str(tmp_path)
    assert captured["capture_output"] is True
    assert captured["text"] is True
    assert captured["encoding"] == "utf-8"
    assert captured["errors"] == "replace"
    assert captured["timeout"] == 120
    assert "env" in captured


def test_real_runner_output_over_cap_is_truncated_error(tmp_path):
    code = (
        "import json,sys; sys.stdout.write(json.dumps("
        "[{'file':'a.py','line':1,'message':'x'*5000} for _ in range(400)]))"
    )
    cmd = f"{shlex.quote(sys.executable)} -P -c {shlex.quote(code)}"
    result = run_tool_result(
        cmd,
        tmp_path,
        lambda output, _path: json.loads(output),
    )

    assert result.status == "error"
    assert result.error_kind == "output_truncated"
    assert result.entries == []


def test_scan_deadline_exhausted_refuses_before_spawn(tmp_path):
    marker = tmp_path / "spawned"
    code = f"open({str(marker)!r}, 'w').write('spawned')"
    cmd = f"{shlex.quote(sys.executable)} -P -c {shlex.quote(code)}"
    runtime = RuntimeContext(
        project_root=tmp_path,
        child_process_deadline=time.monotonic() - 1,
    )
    with runtime_scope(runtime):
        result = run_tool_result(cmd, tmp_path, lambda _o, _p: [])

    assert result.status == "error"
    assert result.error_kind == "tool_timeout"
    assert not marker.exists()
