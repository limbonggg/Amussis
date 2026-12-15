"""A Rust tool detector that could not run must not report a pass.

`detect clippy_warning|cargo_error|rustdoc_warning` used to print
"<tool> unavailable" (or a `status: "error"` JSON payload) and return, so the
process exited 0 and a caller branching on the exit status read an unmeasured
check as clean. The distinction has to hold in both directions: a tool that ran
and found nothing is still a clean, exit-0 result, and a run that did find
something must still show those findings.

The stubs go in at `run_bounded` inside `rust.tools`, because that is the
one seam all three runners share -- the command closures capture the
cargo/rustdoc runners by value when the registry is built, so patching
those module attributes would miss `rustdoc_warning`.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis.base.exception_sets import EXIT_FAILURE, CommandError
from amussis.languages.rust import commands as rust_commands
from amussis.languages.rust.phases import tool_phase_clippy

TOOL_COMMANDS = {
    "clippy_warning": ("cargo clippy", "warning"),
    "cargo_error": ("cargo check", "error"),
    "rustdoc_warning": ("cargo rustdoc", "error"),
}

_TOOL_CODES = {
    "clippy_warning": "clippy::unwrap_used",
    "cargo_error": "E0425",
    "rustdoc_warning": "rustdoc::broken_intra_doc_links",
}


@pytest.fixture
def workspace(tmp_path):
    """A one-crate workspace shaped so `cargo metadata` has a lib to rustdoc."""
    (tmp_path / "Cargo.toml").write_text('[package]\nname = "probe"\n')
    (tmp_path / "src").mkdir()
    (tmp_path / "src/lib.rs").write_text("pub fn value() {}\n")
    return tmp_path


def metadata_json(workspace: Path) -> str:
    return json.dumps(
        {
            "workspace_members": ["probe-id"],
            "packages": [
                {
                    "id": "probe-id",
                    "name": "probe",
                    "manifest_path": str(workspace / "Cargo.toml"),
                    "targets": [{"kind": ["lib"], "crate_types": ["lib"]}],
                }
            ],
        }
    )


def diagnostic(workspace: Path, level: str, command_key: str = "clippy_warning") -> str:
    return json.dumps(
        {
            "reason": "compiler-message",
            "message": {
                "level": level,
                "message": "example diagnostic",
                "code": {"code": _TOOL_CODES[command_key]},
                "spans": [
                    {
                        "file_name": str(workspace / "src/lib.rs"),
                        "line_start": 1,
                        "is_primary": True,
                    }
                ],
            },
        }
    )


def install_tool(
    monkeypatch, workspace: Path, *, tool: subprocess.CompletedProcess | BaseException
):
    """Answer `cargo metadata` and hand every other cargo call ``tool``."""
    calls: list[list[str]] = []

    def runner(args, **kwargs):
        del kwargs
        calls.append(list(args))
        if any("metadata" in str(arg) for arg in args):
            return subprocess.CompletedProcess(args, 0, metadata_json(workspace), "")
        if isinstance(tool, BaseException):
            raise tool
        return subprocess.CompletedProcess(
            args, tool.returncode, tool.stdout, tool.stderr
        )

    monkeypatch.setattr("amussis.languages.rust.tools.run_bounded", runner)
    return calls


@pytest.fixture(params=sorted(TOOL_COMMANDS))
def tool_command(request, workspace, monkeypatch):
    key = request.param
    tool_name, level = TOOL_COMMANDS[key]

    def arm(result):
        return install_tool(monkeypatch, workspace, tool=result)

    return rust_commands.get_detect_commands()[key], tool_name, level, arm, key


def args_for(path, *, json_flag=False, top=20):
    return SimpleNamespace(path=str(path), json=json_flag, top=top)


@pytest.mark.parametrize("json_flag", [False, True])
def test_missing_tool_refuses_and_names_it(tool_command, workspace, json_flag, capsys):
    command, tool_name, _, arm, _key = tool_command
    arm(FileNotFoundError(2, "No such file or directory", "cargo"))

    with pytest.raises(CommandError) as excinfo:
        command(args_for(workspace, json_flag=json_flag))

    assert excinfo.value.exit_code == EXIT_FAILURE
    assert tool_name in excinfo.value.message
    assert "tool_not_found" in excinfo.value.message
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "findings." not in captured.out


def test_incomplete_run_with_findings_shows_them_then_refuses(
    tool_command, workspace, capsys
):
    """`cargo check` exits 101 *because* it found errors: keep the findings."""
    command, tool_name, level, arm, key = tool_command
    arm(
        subprocess.CompletedProcess(
            [], 101, diagnostic(workspace, level, key), "build failed"
        )
    )

    with pytest.raises(CommandError) as excinfo:
        command(args_for(workspace, json_flag=True))

    payload = json.loads(capsys.readouterr().out)
    assert payload["count"] == 1
    assert payload["entries"][0]["file"] == "src/lib.rs"
    assert payload["status"] == "error"
    assert payload["error_kind"] == "tool_failed"
    assert excinfo.value.exit_code == EXIT_FAILURE
    assert tool_name in excinfo.value.message
    assert "1 finding" in excinfo.value.message


def test_incomplete_run_with_findings_prints_rows_in_text_mode(
    tool_command, workspace, capsys
):
    command, tool_name, level, arm, key = tool_command
    arm(
        subprocess.CompletedProcess(
            [], 101, diagnostic(workspace, level, key), "build failed"
        )
    )

    with pytest.raises(CommandError):
        command(args_for(workspace))

    out = capsys.readouterr().out
    assert "src/lib.rs" in out
    assert f"{tool_name}: 1" in out


def test_tool_that_ran_and_found_nothing_is_clean(tool_command, workspace, capsys):
    command, tool_name, _, arm, _key = tool_command
    arm(subprocess.CompletedProcess([], 0, "", ""))

    command(args_for(workspace))

    assert f"No {tool_name} findings." in capsys.readouterr().out


def test_tool_that_ran_and_found_findings_is_clean(tool_command, workspace, capsys):
    command, tool_name, level, arm, key = tool_command
    arm(subprocess.CompletedProcess([], 0, diagnostic(workspace, level, key), ""))

    command(args_for(workspace, json_flag=True))

    payload = json.loads(capsys.readouterr().out)
    assert payload["count"] == 1
    assert payload["entries"][0]["file"] == "src/lib.rs"


def test_scan_phase_stays_tolerant_when_tool_is_absent(workspace, monkeypatch):
    """`scan` calls the phases in bulk; an absent linter must not kill it."""
    install_tool(monkeypatch, workspace, tool=FileNotFoundError(2, "missing", "cargo"))
    lang = SimpleNamespace(detector_coverage={}, coverage_warnings=[])

    issues, potentials = tool_phase_clippy().run(workspace, lang)

    assert issues == []
    assert potentials == {}
    assert lang.coverage_warnings[0]["status"] == "reduced"
    assert lang.coverage_warnings[0]["reason"] == "tool_not_found"

    with pytest.raises(CommandError) as excinfo:
        rust_commands.cmd_clippy_warning(args_for(workspace))

    assert "cargo clippy" in excinfo.value.message
    assert "tool_not_found" in excinfo.value.message


@pytest.mark.parametrize("json_flag", [False, True])
def test_rustdoc_without_a_library_target_says_nothing_was_checked(
    workspace, monkeypatch, json_flag, capsys
):
    """A bin-only crate has no `--lib` target, so rustdoc never ran.

    The old output was the green "No cargo rustdoc findings." line, which reads
    as a measured clean result for a tool that never executed.
    """
    bin_only = json.dumps(
        {
            "workspace_members": ["probe-id"],
            "packages": [
                {
                    "id": "probe-id",
                    "name": "probe",
                    "manifest_path": str(workspace / "Cargo.toml"),
                    "targets": [{"kind": ["bin"], "crate_types": ["bin"]}],
                }
            ],
        }
    )
    calls: list[list[str]] = []

    def runner(args, **kwargs):
        del kwargs
        calls.append(list(args))
        return subprocess.CompletedProcess(args, 0, bin_only, "")

    monkeypatch.setattr("amussis.languages.rust.tools.run_bounded", runner)

    rust_commands.cmd_rustdoc_warning(args_for(workspace, json_flag=json_flag))

    out = capsys.readouterr().out
    assert "No cargo rustdoc findings." not in out
    assert "did not run" in out or json_flag
    if json_flag:
        payload = json.loads(out)
        assert payload["count"] == 0
        assert payload["skipped"] == "no_library_packages"
        assert "no library package in scope" in payload["message"]
    else:
        assert "no library package in scope" in out
    assert len(calls) == 1
    assert Path(calls[0][0]).stem == "cargo"
    assert calls[0][1] == "metadata"


@pytest.mark.parametrize(
    ("command_name", "tool_name"),
    [("cmd_clippy_warning", "cargo clippy"), ("cmd_cargo_error", "cargo check")],
)
def test_configuration_error_names_the_tool(
    command_name, tool_name, workspace, monkeypatch
):
    """`tool_configuration`'s own message names no tool; the refusal must."""
    monkeypatch.setenv("AMUSSIS_RUST_TOOL_TIMEOUT", "invalid")
    command = getattr(rust_commands, command_name)

    with pytest.raises(CommandError) as excinfo:
        command(args_for(workspace))

    assert excinfo.value.exit_code == EXIT_FAILURE
    assert "tool_configuration" in excinfo.value.message
    assert tool_name in excinfo.value.message
