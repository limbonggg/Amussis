"""Built-in tool specs run as literal argv without shell redirection."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from amussis.languages import get_lang
from amussis.languages._framework.generic_parts import tool_factories
from amussis.languages._framework.generic_parts.tool_runner import (
    ToolRunResult,
    resolve_command_argv,
)
from amussis.languages._framework.registry.discovery import load_all
from amussis.languages.rust.tools import (
    CARGO_ERROR_CMD,
    CARGO_ERROR_DEFAULT_FEATURES_CMD,
    CLIPPY_BACKLOG_CMD,
    CLIPPY_WARNING_CMD,
    RUSTDOC_CONSOLIDATED_CMD,
    RUSTDOC_WARNING_CMD,
    build_rustdoc_warning_cmd,
)

GENERIC_TOOL_PHASES = {
    "bash": "shellcheck_warning",
    "erlang": "dialyzer_warning",
    "java": "pmd_violation",
    "lua": "luacheck_warning",
    "perl": "perlcritic_violation",
}

RUST_COMMANDS = (
    CARGO_ERROR_CMD,
    CARGO_ERROR_DEFAULT_FEATURES_CMD,
    CLIPPY_WARNING_CMD,
    CLIPPY_BACKLOG_CMD,
    RUSTDOC_WARNING_CMD,
    RUSTDOC_CONSOLIDATED_CMD,
    build_rustdoc_warning_cmd("demo-crate"),
)


def _builtin_phase_command(
    monkeypatch, tmp_path: Path, lang_name: str, detector_id: str
) -> str:
    captured: dict[str, str] = {}

    def fake_run_tool_result(cmd, *args, **kwargs):
        del args, kwargs
        captured["cmd"] = cmd
        return ToolRunResult(entries=[], status="empty")

    monkeypatch.setattr(tool_factories, "run_tool_result", fake_run_tool_result)
    cfg = get_lang(lang_name)
    phase = next(p for p in cfg.phases if p.detector_ids == (detector_id,))
    phase.run(tmp_path, SimpleNamespace(exclusions=()))
    return captured["cmd"]


@pytest.mark.parametrize("lang_name", sorted(GENERIC_TOOL_PHASES))
def test_generic_builtin_specs_have_no_shell_redirection(
    monkeypatch, tmp_path: Path, lang_name: str
) -> None:
    load_all()
    cmd = _builtin_phase_command(
        monkeypatch, tmp_path, lang_name, GENERIC_TOOL_PHASES[lang_name]
    )
    assert "2>&1" not in cmd
    with patch(
        "amussis.languages._framework.generic_parts.tool_runner.resolve_tool_path",
        return_value="/usr/bin/tool",
    ):
        argv = resolve_command_argv(cmd, scan_root=tmp_path)
    if lang_name == "bash":
        assert argv[0] == sys.executable
    else:
        assert argv[0] == "/usr/bin/tool"
    assert "/bin/sh" not in argv and "cmd.exe" not in argv


def test_rust_builtin_specs_have_no_shell_redirection() -> None:
    assert all("2>&1" not in command for command in RUST_COMMANDS)


@pytest.mark.parametrize("command", RUST_COMMANDS)
def test_rust_builtin_specs_resolve_to_direct_argv(
    tmp_path: Path, command: str
) -> None:
    with patch(
        "amussis.languages._framework.generic_parts.tool_runner.resolve_tool_path",
        return_value="/usr/bin/cargo",
    ):
        argv = resolve_command_argv(command, scan_root=tmp_path)
    assert argv[0] == "/usr/bin/cargo"
    assert "/bin/sh" not in argv and "cmd.exe" not in argv


def test_quoted_shell_meta_command_resolves_to_direct_argv(tmp_path: Path) -> None:
    cmd = "Rscript -e \"lintr::lint_dir('.')\""
    with patch(
        "amussis.languages._framework.generic_parts.tool_runner.resolve_tool_path",
        return_value="/usr/bin/Rscript",
    ):
        argv = resolve_command_argv(cmd, scan_root=tmp_path)
    assert argv == ["/usr/bin/Rscript", "-e", "lintr::lint_dir('.')"]
