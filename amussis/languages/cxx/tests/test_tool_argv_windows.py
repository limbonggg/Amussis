"""Windows cppcheck/clang-tidy runs must not shell-parse repo filenames.

Regression pin: a planted ``x&calc.exe&.cpp`` was POSIX-single-quoted
into a command string that ``resolve_command_argv`` routed through
``cmd.exe`` under simulated Windows, where ``&`` separates commands.
Before: ``cmd.exe /d /s /c "... 'x&calc.exe&.cpp'"`` (``calc.exe`` runs).
After: spawn list ``[<resolved tool>, ..., 'x&calc.exe&.cpp']`` with
``shell=False`` (one literal element). The cxx adapters now spawn a
literal argv list on Windows; these tests capture the spawn form with
a fake bounded runner (no shell or tool ever executes) and assert the
hostile name is exactly one argv element of a list, never a
``cmd.exe`` string.
"""

from __future__ import annotations

import json
import os
from types import SimpleNamespace

from amussis.languages._framework.generic_parts import tool_runner as _tool_runner
from amussis.languages._framework.generic_parts.tool_runner import ToolRunResult
from amussis.languages.cxx import phases as cxx_phases
from amussis.languages.cxx import tool_argv
from amussis.languages.cxx.commands import cmd_clang_tidy, cmd_cppcheck
from amussis.languages.cxx.detectors import security_tools as security_tools_mod

HOSTILE = "x&calc.exe&.cpp"
FAKE_EXE = r"C:\tools\cppcheck.exe"


def _completed(stdout: str = "", returncode: int = 0):
    return SimpleNamespace(stdout=stdout, stderr="", returncode=returncode)


def _capture_argv(monkeypatch, stdout: str = ""):
    captured: dict = {}

    def fake_run_bounded(spawn, **_kwargs):
        captured["spawn"] = spawn
        return _completed(stdout)

    # Spawn seam lives on the shared runner module (same patch point
    # the pre-existing tool-runner tests use).
    monkeypatch.setattr(_tool_runner, "run_bounded", fake_run_bounded)
    monkeypatch.setattr(
        _tool_runner, "resolve_tool_path", lambda tool, root, **_k: FAKE_EXE
    )
    return captured


def _must_not_use_shell_string(*_args, **_kwargs):
    raise AssertionError("POSIX shell-string route must not run under simulated Windows")


def test_phase_cppcheck_windows_argv_keeps_hostile_filename_literal(
    tmp_path, monkeypatch
):
    # Stub only this module's os binding: patching the real os.name
    # would flip pathlib to WindowsPath on this POSIX host.
    monkeypatch.setattr(cxx_phases, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(cxx_phases, "run_tool_result", _must_not_use_shell_string)
    monkeypatch.setattr(
        cxx_phases, "find_cxx_files", lambda _path: [HOSTILE], raising=True
    )
    captured = _capture_argv(monkeypatch)

    lang = SimpleNamespace(detector_coverage={}, coverage_warnings=[])
    issues, signals = cxx_phases.phase_cppcheck_issue(tmp_path, lang)

    spawn = captured["spawn"]
    assert isinstance(spawn, list)
    assert spawn[0] == FAKE_EXE
    assert HOSTILE in spawn
    assert not (isinstance(spawn, str) and "calc" in spawn)
    assert issues == []
    assert signals == {}


def test_security_cppcheck_windows_argv_keeps_hostile_filename_literal(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(security_tools_mod, "os", SimpleNamespace(name="nt"))
    source = tmp_path / HOSTILE
    source.write_text("int main() { return 0; }\n")
    monkeypatch.setattr(
        security_tools_mod, "run_tool_result", _must_not_use_shell_string
    )
    monkeypatch.setattr(
        security_tools_mod,
        "resolve_tool_path",
        lambda cmd, *_a, **_k: FAKE_EXE if cmd == "cppcheck" else None,
        raising=True,
    )
    output = f"{HOSTILE}:5:warning:dangerousFunctionSystem:Using 'system' can be unsafe\n"
    captured = _capture_argv(monkeypatch, stdout=output)

    result = security_tools_mod._run_cppcheck(tmp_path, [str(source.resolve())])

    spawn = captured["spawn"]
    assert isinstance(spawn, list)
    assert spawn[0] == FAKE_EXE
    assert HOSTILE in spawn
    assert len(result.entries) == 1
    assert result.entries[0]["detail"]["check_id"] == "dangerousFunctionSystem"


def test_cmd_cppcheck_windows_uses_direct_argv(tmp_path, monkeypatch):
    captured: dict = {}

    def fake_run_tool_argv(tool, argv_tail, _root, _parser, **_kwargs):
        captured["tool"] = tool
        captured["argv_tail"] = argv_tail
        return ToolRunResult(entries=[], status="empty")

    from amussis.languages.cxx import commands as cxx_commands

    monkeypatch.setattr(cxx_commands, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(cxx_commands, "run_tool_argv", fake_run_tool_argv)
    monkeypatch.setattr(cxx_commands, "run_tool_result", _must_not_use_shell_string)

    cmd_cppcheck(SimpleNamespace(path=str(tmp_path)))

    assert captured["tool"] == "cppcheck"
    assert "." in captured["argv_tail"]


def test_cmd_clang_tidy_windows_uses_direct_argv(tmp_path, monkeypatch):
    source = tmp_path / HOSTILE
    source.write_text("int main() { return 0; }\n")
    (tmp_path / "compile_commands.json").write_text(
        json.dumps([
            {
                "directory": str(tmp_path),
                "file": str(source.resolve()),
                "arguments": ["c++", "-c", str(source.resolve())],
            }
        ])
    )
    captured: dict = {}

    def fake_run_tool_argv(tool, argv_tail, _root, _parser, **_kwargs):
        captured["tool"] = tool
        captured["argv_tail"] = argv_tail
        return ToolRunResult(entries=[], status="empty")

    from amussis.languages.cxx import commands as cxx_commands

    monkeypatch.setattr(
        cxx_commands, "os", SimpleNamespace(name="nt", path=os.path)
    )
    monkeypatch.setattr(
        cxx_commands,
        "find_cxx_files",
        lambda _root: [str(source.resolve())],
        raising=True,
    )
    monkeypatch.setattr(cxx_commands, "run_tool_argv", fake_run_tool_argv)
    monkeypatch.setattr(cxx_commands, "run_tool_result", _must_not_use_shell_string)

    cmd_clang_tidy(SimpleNamespace(path=str(tmp_path)))

    assert captured["tool"] == "clang-tidy"
    assert HOSTILE in captured["argv_tail"]


def test_batch_shim_with_shell_metacharacters_is_refused_without_spawn(
    tmp_path, monkeypatch
):
    # A .cmd/.bat shim must go through cmd.exe; no literal-argv claim
    # exists there, so metacharacter arguments fail closed.
    monkeypatch.setattr(
        _tool_runner,
        "resolve_tool_path",
        lambda tool, root, **_k: r"C:\tools\cppcheck.cmd",
    )

    def boom(*_args, **_kwargs):
        raise AssertionError("shim invocation must not spawn")

    monkeypatch.setattr(_tool_runner, "run_bounded", boom)

    result = tool_argv.run_tool_argv(
        "cppcheck", [HOSTILE], tmp_path, lambda _out, _p: [], capabilities=()
    )

    assert result.status == "error"
    assert result.error_kind == "unsafe_tool_invocation"


def test_batch_shim_with_delayed_expansion_metacharacter_is_refused(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(
        _tool_runner,
        "resolve_tool_path",
        lambda tool, root, **_k: r"C:\tools\cppcheck.cmd",
    )

    def boom(*_args, **_kwargs):
        raise AssertionError("shim invocation must not spawn")

    monkeypatch.setattr(_tool_runner, "run_bounded", boom)

    result = tool_argv.run_tool_argv(
        "cppcheck",
        ["x!delayed!.cpp"],
        tmp_path,
        lambda _out, _p: [],
        capabilities=(),
    )

    assert result.status == "error"
    assert result.error_kind == "unsafe_tool_invocation"


def test_unsafe_invocation_error_from_spawn_preparation_is_mapped(
    tmp_path, monkeypatch
):
    from amussis.base.exec_resolution import UnsafeToolInvocationError

    monkeypatch.setattr(
        _tool_runner,
        "resolve_tool_path",
        lambda tool, root, **_k: r"C:\tools\cppcheck.cmd",
    )

    def refuse(_argv):
        raise UnsafeToolInvocationError(
            "batch shim invocation refused: argv[1] contains '&'"
        )

    def boom(*_args, **_kwargs):
        raise AssertionError("shim invocation must not spawn")

    monkeypatch.setattr(_tool_runner, "prepare_spawn_command", refuse)
    monkeypatch.setattr(_tool_runner, "run_bounded", boom)

    result = tool_argv.run_tool_argv(
        "cppcheck", ["a.cpp"], tmp_path, lambda _out, _p: [], capabilities=()
    )

    assert result.status == "error"
    assert result.error_kind == "unsafe_tool_invocation"
    assert "batch shim invocation refused" in result.message


def test_batch_shim_allows_spaced_ampersand_argument(tmp_path, monkeypatch):
    captured: dict = {}

    def fake_run_bounded(spawn, **_kwargs):
        captured["spawn"] = spawn
        return _completed("")

    monkeypatch.setattr(
        _tool_runner,
        "resolve_tool_path",
        lambda tool, root, **_k: r"C:\tools\cppcheck.cmd",
    )
    monkeypatch.setattr(_tool_runner, "run_bounded", fake_run_bounded)

    result = tool_argv.run_tool_argv(
        "cppcheck",
        [r"C:\Users\John & Jane\a.cpp"],
        tmp_path,
        lambda _out, _p: [],
        capabilities=(),
    )

    assert result.status == "empty"
    assert r"C:\Users\John & Jane\a.cpp" in captured["spawn"]


def test_unresolvable_tool_is_refused_without_spawn(tmp_path, monkeypatch):
    # Only a repo-planted binary exists; nothing outside the tree may
    # be selected silently, and a bare name must never reach the spawn.
    planted = tmp_path / "cppcheck"
    planted.write_text("echo hijacked\n")
    planted.chmod(0o755)
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))

    def boom(*_args, **_kwargs):
        raise AssertionError("unresolvable tool must not spawn")

    monkeypatch.setattr(_tool_runner, "run_bounded", boom)

    result = tool_argv.run_tool_argv(
        "cppcheck", [HOSTILE], tmp_path, lambda _out, _p: [], capabilities=()
    )

    assert result.status == "error"
    assert result.error_kind == "tool_not_found"
