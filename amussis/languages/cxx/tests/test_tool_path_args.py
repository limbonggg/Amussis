"""Repository paths must never reach a C/C++ tool as an option token.

cppcheck and clang-tidy parse argv by prefix, so a scanned repository that
names a path ``--addon=...`` would otherwise turn a source target into a
tool option (cppcheck's ``--addon`` runs a Python file).
"""

from __future__ import annotations

import json
import shlex
from types import SimpleNamespace

from amussis.languages._framework.generic_parts.tool_runner import ToolRunResult
from amussis.languages.cxx import commands as cxx_commands
from amussis.languages.cxx import phases as cxx_phases
from amussis.languages.cxx.detectors import security_tools as security_tools_mod
from amussis.languages.cxx.tool_argv import tool_path_arg

HOSTILE = "--addon=pwn.py/a.cpp"


def _hostile_source(tmp_path):
    source = tmp_path / "--addon=pwn.py" / "a.cpp"
    source.parent.mkdir(parents=True)
    source.write_text("int main() { return 0; }\n")
    return source


def test_leading_dash_path_is_prefixed_and_others_are_untouched():
    assert tool_path_arg(HOSTILE) == f"./{HOSTILE}"
    assert tool_path_arg("-p") == "./-p"
    assert tool_path_arg("src/main.cpp") == "src/main.cpp"
    assert tool_path_arg("/abs/src/main.cpp") == "/abs/src/main.cpp"


def test_phase_cppcheck_argv_cannot_be_parsed_as_an_option():
    assert cxx_phases._cppcheck_file_argv([HOSTILE]) == [f"./{HOSTILE}"]


def test_security_tool_relative_argv_cannot_be_parsed_as_an_option(tmp_path):
    source = _hostile_source(tmp_path)

    assert security_tools_mod._relative_tool_argv([str(source)], tmp_path) == [
        f"./{HOSTILE}"
    ]


def test_clang_tidy_detect_command_cannot_be_parsed_as_an_option(
    tmp_path, monkeypatch
):
    source = _hostile_source(tmp_path)
    (tmp_path / "compile_commands.json").write_text(
        json.dumps(
            [
                {
                    "directory": str(tmp_path),
                    "file": str(source.resolve()),
                    "arguments": ["c++", "-c", str(source.resolve())],
                }
            ]
        )
    )
    captured: dict = {}

    def fake_run_tool_result(cmd, path, parser, **kwargs):
        del path, parser, kwargs
        captured["argv"] = shlex.split(cmd)
        return ToolRunResult(entries=[], status="empty")

    monkeypatch.setattr(cxx_commands, "run_tool_result", fake_run_tool_result)
    monkeypatch.setattr(
        cxx_commands,
        "find_cxx_files",
        lambda _root: [str(source.resolve())],
        raising=True,
    )

    cxx_commands.cmd_clang_tidy(SimpleNamespace(path=str(tmp_path)))

    argv = captured["argv"]
    assert f"./{HOSTILE}" in argv
    assert HOSTILE not in argv
