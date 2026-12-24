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
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from amussis.base.exec_resolution import cmd_exe_path
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.languages._framework.generic_parts.parsers import ToolParserError
from amussis.languages._framework.generic_parts.tool_result import ToolRunResult
from amussis.languages._framework.generic_parts.tool_runner import (
    _direct_interpreter_argv,
    output_truncated_message,
    resolve_command_argv,
    run_tool_result,
)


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


def test_the_preview_neutralises_terminal_controls(tmp_path):
    """Tool output is repository content and reaches the operator's terminal.

    ``emit_error`` prints the message raw, so a hostile file name in the
    output could carry OSC 52 (clipboard), a title change or a screen clear.
    The readable text must survive; the control bytes must not.
    """
    hostile = (
        "\x1b]52;c;cHduZWQ=\x07"  # OSC 52: set the clipboard
        "\x1b]0;pwned\x07"  # OSC 0: set the window title
        "\x1b[2J\x1b[31mcouldn't find eslint.config\x1b[0m"
    )

    result = run_tool_result(
        "/bin/true",
        tmp_path,
        _decode_error_parser,
        run_subprocess=lambda *_a, **_k: _completed(hostile, "", returncode=2),
    )

    assert "couldn't find eslint.config" in result.message
    assert "\x1b" not in result.message
    assert "\x07" not in result.message


def test_tool_result_entries_neutralise_terminal_controls():
    """Entry file, message and summary fields are repository content too."""
    hostile_file = "\x1b]52;c;cHduZWQ=\x07\x1b[2Jsrc/app.hs\n\t"
    hostile_message = "\x1b[31mRedundant bracket\x1b[0m\x1b]0;pwned\x07\t"
    source = {
        "file": hostile_file,
        "line": 4,
        "message": hostile_message,
        "summary": "clean summary\n",
        "detail": {"keep": True},
    }
    multiline = {
        "file": "src/\napp.hs",
        "line": 7,
        "message": "Redundant\tbracket",
        "summary": "one\r\ntwo",
    }

    result = ToolRunResult(entries=[source, multiline], status="ok")

    entry, embedded = result.entries
    assert entry["file"] == "src/app.hs"
    assert entry["message"] == "Redundant bracket"
    assert entry["summary"] == "clean summary"
    assert entry["detail"] == {"keep": True}
    assert embedded["file"] == "src/ app.hs"
    assert embedded["message"] == "Redundant bracket"
    assert embedded["summary"] == "one two"
    for field in ("file", "message", "summary"):
        assert "\n" not in entry[field] and "\t" not in entry[field]
        assert "\n" not in embedded[field] and "\t" not in embedded[field]
    assert source["file"] == hostile_file


def test_the_preview_truncates_visible_text_not_controls(tmp_path):
    """The 160-char budget must count what is displayed, not invisible bytes."""
    hostile = "\x1b[31m" * 200 + "x" * 500

    result = run_tool_result(
        "/bin/true",
        tmp_path,
        _decode_error_parser,
        run_subprocess=lambda *_a, **_k: _completed(hostile, "", returncode=2),
    )

    assert result.message.endswith("...")
    assert result.message.count("x") > 100


def test_a_parser_exception_message_is_neutralised(tmp_path):
    """The parser's own text is another route from tool output to the terminal."""

    def hostile_parser(_output: str, _path: Path) -> list[dict]:
        raise ValueError(
            "bad row\nforged\tcolumn \x1b[2J\x1b]52;c;cHduZWQ=\x07"
        )

    result = run_tool_result(
        "/bin/true",
        tmp_path,
        hostile_parser,
        run_subprocess=lambda *_a, **_k: _completed("payload", "", returncode=1),
    )

    assert "bad row" in result.message
    assert "\n" not in result.message
    assert "\t" not in result.message
    assert "\x1b" not in result.message
    assert "\x07" not in result.message


def test_tool_run_result_message_is_single_line():
    result = ToolRunResult(
        entries=[],
        status="error",
        message="line1\nline2\tcol",
    )

    assert result.message == "line1 line2 col"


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


def test_truncated_message_remedy_is_user_reachable():
    message = output_truncated_message(tool="perlcritic", max_output_bytes=1024)

    assert "1024-byte cap" in message
    assert "narrow the scan scope" in message
    assert "--exclude" in message
    assert "max_output_bytes" not in message
    assert "larger" not in message


def test_batch_shim_metacharacter_refusal_is_a_tool_error(tmp_path, monkeypatch):
    def boom(*_args, **_kwargs):
        raise AssertionError("a refused batch shim must not spawn")

    monkeypatch.setattr(
        "amussis.languages._framework.generic_parts.tool_runner.resolve_tool_path",
        lambda *_a, **_k: r"C:\tools\perlcritic.bat",
    )
    monkeypatch.setattr("amussis.base.exec_resolution.os.name", "nt")
    result = run_tool_result(
        "perlcritic --verbose '%g:%L:%c: %m\\n' .",
        tmp_path,
        lambda _output, _path: [],
        run_subprocess=boom,
    )

    assert result.status == "error"
    assert result.error_kind == "unsafe_tool_invocation"
    assert result.entries == []
    assert result.message is not None
    assert "cmd.exe metacharacter" in result.message
    assert "native executable" in result.message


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


def test_interpreter_payload_with_shell_meta_is_direct_argv_under_windows_rules(
    tmp_path,
):
    # The -c payload is data, not a shell script: its ';'/'()' must not
    # route the command through cmd.exe, which cannot parse the POSIX
    # single-quoted string these producers build. Simulated Windows
    # (os.name) on this POSIX host; a fake runner captures the argv
    # spawn would receive, so no shell is ever executed.
    code = "import json; print('[]')"
    cmd = f"{shlex.quote(sys.executable)} -P -c {shlex.quote(code)}"
    captured: dict = {}

    def fake_run(argv, **kwargs):
        captured["argv"] = argv
        return _completed("[]\n", "", 0)

    with patch(
        "amussis.languages._framework.generic_parts.tool_runner.os.name", "nt"
    ):
        result = run_tool_result(
            cmd,
            tmp_path,
            lambda output, _path: json.loads(output),
            run_subprocess=fake_run,
        )

    assert captured["argv"] == [sys.executable, "-P", "-c", code]
    assert result.status == "empty"
    assert result.error_kind is None


def test_quoted_windows_interpreter_path_is_direct_argv_not_bare_or_shell(
    tmp_path, monkeypatch
):
    # Both dialects producers emit --- POSIX shlex.quote and Windows
    # list2cmdline --- must normalize to the same direct argv. The
    # quoted path (spaces included) is the running interpreter, not an
    # ordinary bare name for _resolve_shell_command to rewrite or
    # refuse, and never a cmd.exe payload.
    win_exe = r"C:\Program Files\Python311\python.exe"
    code = "import json; print('[]')"
    monkeypatch.setattr(sys, "executable", win_exe)
    posix_cmd = f"{shlex.quote(win_exe)} -P -c {shlex.quote(code)}"
    windows_cmd = subprocess.list2cmdline([win_exe, "-P", "-c", code])

    with patch(
        "amussis.languages._framework.generic_parts.tool_runner.os.name", "nt"
    ):
        assert resolve_command_argv(posix_cmd, scan_root=tmp_path) == [
            win_exe,
            "-P",
            "-c",
            code,
        ]
        assert resolve_command_argv(windows_cmd, scan_root=tmp_path) == [
            win_exe,
            "-P",
            "-c",
            code,
        ]


def test_interpreter_with_unquoted_shell_operator_stays_shell_routed():
    # Only *quoted* payload metacharacters are data. An unquoted
    # operator makes the string a real shell command, so the direct
    # path must not swallow `2>&1` as a literal interpreter argument.
    code = "import json; print('[]')"
    cmd = f"{shlex.quote(sys.executable)} -P -c {shlex.quote(code)} 2>&1"

    argv = resolve_command_argv(cmd)

    if os.name == "nt":
        assert argv == [cmd_exe_path(), "/d", "/s", "/c", cmd]
    else:
        assert argv == ["/bin/sh", "-c", cmd]


def test_quoted_shell_meta_r_expression_runs_direct_argv(tmp_path):
    # R lintr's -e expression contains quoted parentheses. They are data,
    # not shell syntax, so the command must reach the runner as direct argv.
    cmd = "Rscript -e \"lintr::lint_dir('.')\""
    with patch(
        "amussis.languages._framework.generic_parts.tool_runner.resolve_tool_path",
        return_value="/usr/bin/Rscript",
    ):
        argv = resolve_command_argv(cmd, scan_root=tmp_path)

    assert argv == ["/usr/bin/Rscript", "-e", "lintr::lint_dir('.')"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX path identity only")
def test_backslash_spelled_interpreter_is_not_direct_on_posix():
    # ntpath forms must not leak into POSIX verification: a
    # backslash-spelled copy of the POSIX interpreter path is not
    # the running interpreter here, so it must not take the
    # running-interpreter shortcut. Quoted payload metacharacters
    # are data for direct tokenization, so the command falls to the
    # generic direct-argv path rather than the shell arm.
    code = "import json; print('[]')"
    backslash_exe = sys.executable.replace("/", "\\")
    cmd = f"{shlex.quote(backslash_exe)} -P -c {shlex.quote(code)}"

    assert _direct_interpreter_argv(cmd) is None
    assert resolve_command_argv(cmd) == [backslash_exe, "-P", "-c", code]


def test_bare_python_name_with_meta_payload_is_not_direct_interpreter(tmp_path):
    # The direct-interpreter path is only for the verified running
    # interpreter path. A bare `python` can be a repo-planted binary
    # under the scan cwd on Windows, so it must go through the
    # outside-tree lookup (or refuse) instead of being accepted as
    # the running interpreter verbatim.
    code = "import json; print('[]')"
    cmd = f"python -c {shlex.quote(code)}"

    with patch(
        "amussis.languages._framework.generic_parts.tool_runner.os.name", "nt"
    ):
        argv = resolve_command_argv(cmd, scan_root=tmp_path)

    assert argv != ["python", "-c", code]
    assert argv[0] != "python"


def test_parser_returning_non_dict_entries_is_shape_error(tmp_path):
    result = run_tool_result(
        "/bin/true",
        tmp_path,
        lambda _o, _p: [1],
        run_subprocess=lambda *_a, **_k: _completed("[]", "", returncode=0),
    )

    assert result.status == "error"
    assert result.error_kind == "parser_shape_error"
    assert "non-object entries" in (result.message or "")
    assert result.entries == []


def test_tool_run_result_tolerates_non_dict_entries():
    from typing import cast

    entries = cast("list[dict]", [1, {"file": "a.py"}])
    result = ToolRunResult(entries=entries, status="ok")

    assert result.entries[0] == 1
    assert result.entries[1] == {"file": "a.py"}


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
