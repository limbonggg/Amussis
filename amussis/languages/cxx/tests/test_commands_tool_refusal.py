"""A C/C++ tool detector that could not run must not report a pass.

`detect cppcheck` and `detect clang_tidy` used to print a yellow notice to
stdout and return, so the process exited 0 and a caller branching on the exit
status read a check that never ran as clean. The distinction the command has to
keep exact: a tool that ran and found nothing is still a clean result.

`clang-tidy -p .` is the harder half. With no compilation database (or one that
lists no command for the scanned file) it analyses nothing but still exits 0,
and real clang-tidy writes the "no database" notices to stderr while its parse
errors -- `'string' file not found` -- go to stdout, where
`run_tool_result` parses them alone. That makes an unconfigured run look like a
successful run with findings, so the command decides from the filesystem.
"""

from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest

import amussis.languages._framework.generic_parts.tool_runner as _tool_runner
from amussis.base.exception_sets import EXIT_FAILURE, CommandError
from amussis.languages.cxx.commands import cmd_clang_tidy, cmd_cppcheck

TOOL_COMMANDS = {
    "cppcheck": ("cppcheck", cmd_cppcheck),
    "clang_tidy": ("clang-tidy", cmd_clang_tidy),
}

NO_DATABASE_STDERR = (
    "Error while trying to load a compilation database:\n"
    'Could not auto-detect compilation database for file "main.cpp"\n'
    "No compilation database found in /repo or any parent directory\n"
    "Running without flags.\n"
)
NO_DATABASE_STDOUT = "main.cpp:1:10: error: 'string' file not found\n"

@pytest.fixture(autouse=True)
def _tools_resolve_outside_tree(monkeypatch):
    marker = {"tool_not_found": False}

    def fake_resolve(tool, *_a, **_k):
        return None if marker["tool_not_found"] else f"/usr/bin/{tool}"

    monkeypatch.setattr(_tool_runner, "resolve_tool_path", fake_resolve)
    return marker


def _fake_run(*, returncode=0, stdout="", stderr=""):
    def run(argv, **_kwargs):
        return subprocess.CompletedProcess(argv, returncode, stdout, stderr)

    return run

def _args(path, *, json_flag=False, top=20):
    return SimpleNamespace(path=str(path), json=json_flag, top=top)

def _database_for(root, *sources):
    """Write a compile_commands.json that lists ``sources`` under ``root``."""
    entries = [
        {
            "directory": str(root),
            "file": str((root / source).resolve()),
            "arguments": ["c++", "-c", str((root / source).resolve())],
        }
        for source in sources
    ]
    (root / "compile_commands.json").write_text(json.dumps(entries))

@pytest.fixture
def project(tmp_path):
    """A scan root with one C++ source, so clang-tidy has a file to check."""
    (tmp_path / "main.cpp").write_text('#include <string>\nint main() { return 0; }\n')
    return tmp_path

@pytest.fixture(params=sorted(TOOL_COMMANDS))
def tool(request):
    return TOOL_COMMANDS[request.param]

@pytest.mark.parametrize("json_flag", [False, True])
def test_missing_tool_refuses_and_names_it(tool, project, monkeypatch, capsys, json_flag):
    label, command = tool

    def missing(argv, **_kwargs):
        raise FileNotFoundError(2, "No such file or directory", argv[0])

    monkeypatch.setattr(_tool_runner, "run_bounded", missing)
    monkeypatch.setattr(
        _tool_runner, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/tool"
    )

    with pytest.raises(CommandError) as excinfo:
        command(_args(project, json_flag=json_flag))

    assert excinfo.value.exit_code == EXIT_FAILURE
    assert label in excinfo.value.message
    assert "tool_not_found" in excinfo.value.message
    out = capsys.readouterr().out
    assert f"No {label} findings." not in out
    if json_flag:
        assert json.loads(out)["error_kind"] == "tool_not_found"

def test_tool_that_ran_and_found_nothing_is_clean(project, monkeypatch, capsys):
    _database_for(project, "main.cpp")
    monkeypatch.setattr(_tool_runner, "run_bounded", _fake_run())

    cmd_clang_tidy(_args(project))

    assert "No clang-tidy findings." in capsys.readouterr().out

def test_cppcheck_that_ran_and_found_nothing_is_clean(project, monkeypatch, capsys):
    """cppcheck needs no compilation database, so a silent run is clean here."""
    monkeypatch.setattr(_tool_runner, "run_bounded", _fake_run())

    cmd_cppcheck(_args(project))

    assert "No cppcheck findings." in capsys.readouterr().out

def test_clang_tidy_on_a_tree_with_no_sources_is_clean(tmp_path, monkeypatch, capsys):
    """Nothing to check is an empty target set, not a failed check."""
    (tmp_path / "README.md").write_text("no code here\n")

    def must_not_run(argv, **_kwargs):
        raise AssertionError("clang-tidy must not run with nothing to check")

    monkeypatch.setattr(_tool_runner, "run_bounded", must_not_run)

    cmd_clang_tidy(_args(tmp_path))

    assert "No clang-tidy findings." in capsys.readouterr().out

def test_tool_failure_refuses_with_a_bounded_excerpt(tool, project, monkeypatch):
    label, command = tool
    monkeypatch.setattr(
        _tool_runner,
        "run_bounded",
        _fake_run(returncode=1, stderr="fatal: could not read configuration\n"),
    )

    with pytest.raises(CommandError) as excinfo:
        command(_args(project))

    assert label in excinfo.value.message
    assert "could not read configuration" in excinfo.value.message
    assert "NOT a clean result" in excinfo.value.message

def test_clang_tidy_without_a_database_refuses(project, monkeypatch, capsys):
    monkeypatch.setattr(
        _tool_runner,
        "run_bounded",
        _fake_run(stdout=NO_DATABASE_STDOUT, stderr=NO_DATABASE_STDERR),
    )

    with pytest.raises(CommandError) as excinfo:
        cmd_clang_tidy(_args(project))

    assert excinfo.value.exit_code == EXIT_FAILURE
    assert "compilation database" in excinfo.value.message
    assert "NOT a clean result" in excinfo.value.message
    assert "No clang-tidy findings." not in capsys.readouterr().out

def test_clang_tidy_without_a_database_and_quiet_output_still_refuses(
    project, monkeypatch
):
    """The database-less notices go to stderr; a silent stdout must not read clean."""
    monkeypatch.setattr(_tool_runner, "run_bounded", _fake_run(stderr=NO_DATABASE_STDERR))

    with pytest.raises(CommandError) as excinfo:
        cmd_clang_tidy(_args(project))

    assert "compilation database" in excinfo.value.message

def test_clang_tidy_with_a_database_that_lists_no_command_refuses(project, monkeypatch):
    """The file existing is not enough: an entry for the source is what configures it."""
    (project / "compile_commands.json").write_text("[]\n")
    monkeypatch.setattr(
        _tool_runner,
        "run_bounded",
        _fake_run(stderr="Skipping /repo/main.cpp. Compile command not found.\n"),
    )

    with pytest.raises(CommandError) as excinfo:
        cmd_clang_tidy(_args(project))

    assert "compile_commands.json" in excinfo.value.message
    assert "skipped every file" in excinfo.value.message

def test_clang_tidy_finds_a_database_above_the_scan_root(tmp_path, monkeypatch, capsys):
    """clang's lookup walks parents, so a DB one level up configures this run."""
    _database_for(tmp_path, "src/main.cpp")
    subdir = tmp_path / "src"
    subdir.mkdir()
    (subdir / "main.cpp").write_text("int main() { return 0; }\n")
    monkeypatch.setattr(_tool_runner, "run_bounded", _fake_run())

    cmd_clang_tidy(_args(subdir))

    assert "No clang-tidy findings." in capsys.readouterr().out

def test_clang_tidy_fails_when_the_tool_exits_nonzero_after_findings(
    project, monkeypatch, capsys
):
    """clang-tidy exits 1 on compiler errors, which stop the remaining checks."""
    _database_for(project, "main.cpp")
    monkeypatch.setattr(
        _tool_runner, "run_bounded", _fake_run(returncode=1, stdout=NO_DATABASE_STDOUT)
    )

    with pytest.raises(CommandError) as excinfo:
        cmd_clang_tidy(_args(project))

    assert excinfo.value.exit_code == EXIT_FAILURE
    assert "exited with code 1" in excinfo.value.message
    assert "NOT a clean result" in excinfo.value.message

def test_cppcheck_fails_when_the_tool_exits_nonzero_after_findings(
    project, monkeypatch, capsys
):
    monkeypatch.setattr(
        _tool_runner,
        "run_bounded",
        _fake_run(returncode=2, stdout="main.cpp:2:5: error: division by zero\n"),
    )

    with pytest.raises(CommandError) as excinfo:
        cmd_cppcheck(_args(project, json_flag=True))

    assert "exited with code 2" in excinfo.value.message
    payload = json.loads(capsys.readouterr().out)
    assert payload["count"] == 1
    assert payload["error_kind"] == "tool_failed"

def test_clang_tidy_reports_findings_from_a_configured_run(project, monkeypatch, capsys):
    _database_for(project, "main.cpp")
    monkeypatch.setattr(
        _tool_runner,
        "run_bounded",
        _fake_run(stdout="main.cpp:2:5: warning: narrowing conversion\n"),
    )

    cmd_clang_tidy(_args(project))

    assert "clang-tidy: 1 findings" in capsys.readouterr().out

def test_clang_tidy_unconfigured_run_shows_findings_then_refuses(
    project, monkeypatch, capsys
):
    """Parse errors from a database-less run are real output, not a clean pass."""
    monkeypatch.setattr(
        _tool_runner,
        "run_bounded",
        _fake_run(stdout=NO_DATABASE_STDOUT, stderr=NO_DATABASE_STDERR),
    )

    with pytest.raises(CommandError):
        cmd_clang_tidy(_args(project, json_flag=True))

    payload = json.loads(capsys.readouterr().out)
    assert payload["count"] == 1
    assert payload["error_kind"] == "tool_configuration"


def test_clang_tidy_refuses_when_the_database_skips_a_scanned_source(
    project, monkeypatch
):
    """A partial database leaves the omitted file unanalysed while exiting 0."""
    (project / "util.cpp").write_text("int util() { return 1; }\n")
    _database_for(project, "main.cpp")
    monkeypatch.setattr(
        _tool_runner,
        "run_bounded",
        _fake_run(stderr="Skipping util.cpp. Compile command not found.\n"),
    )

    with pytest.raises(CommandError) as excinfo:
        cmd_clang_tidy(_args(project))

    message = excinfo.value.message
    assert "1 of 2 scanned sources" in message
    assert "util.cpp" in message
    assert "NOT a clean result" in message


def test_a_configuration_refusal_does_not_tell_the_user_to_install_the_tool(
    project, monkeypatch
):
    """A missing database is not a missing tool; the advice must not conflate them."""
    monkeypatch.setattr(_tool_runner, "run_bounded", _fake_run())

    with pytest.raises(CommandError) as excinfo:
        cmd_clang_tidy(_args(project))

    message = excinfo.value.message
    assert "install" not in message.lower()
    assert "compile_commands.json" in message


def test_a_failed_run_quotes_the_tool_instead_of_blaming_installation(
    tool, project, monkeypatch
):
    """A non-zero exit can be a wrong path or a crash, not a missing binary."""
    label, command = tool
    monkeypatch.setattr(
        _tool_runner, "run_bounded", _fake_run(returncode=1, stderr="nothing to check\n")
    )

    with pytest.raises(CommandError) as excinfo:
        command(_args(project))

    message = excinfo.value.message
    assert "install" not in message.lower()
    assert "nothing to check" in message
