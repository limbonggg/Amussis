"""--untrusted-project consent mapping for the Python subprocess tools.

Ground truth from current code, pinned here:

- import-linter interprets the project's dynamic contracts and imports
  its packages, so it is gated (``reads_project_config`` +
  ``executes_project_tool``) immediately before its spawn; a refusal
  records reduced layer-violation coverage, never a clean run.
- ruff (``--isolated``) reads no project configuration: binary launches
  are inert (``()``), while ``-P`` module-launcher launches (ruff via
  ``python -m``, bandit, pyflakes) gate on ``executes_project_tool``
  because interpreter site-packages resolution can execute
  project-venv-installed code. Bandit additionally runs under an owned
  ``--ini`` stub, so configuration never enters into it.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.languages.python.detectors import bandit_adapter, ruff_cli, unused
from amussis.languages.python.detectors.import_linter_adapter import (
    IMPORT_LINTER_CAPABILITIES,
    detect_with_import_linter_result,
)


def _untrusted(allowed=()):
    return RuntimeContext(
        untrusted_project=True, allowed_tool_capabilities=frozenset(allowed)
    )


def test_python_tool_capability_declarations_are_explicit():
    assert IMPORT_LINTER_CAPABILITIES == (
        "reads_project_config",
        "executes_project_tool",
    )
    assert ruff_cli.RUFF_CAPABILITIES == ()
    assert ruff_cli.RUFF_MODULE_CAPABILITIES == ("executes_project_tool",)
    assert bandit_adapter.BANDIT_CAPABILITIES == ("executes_project_tool",)
    assert unused.PYFLAKES_CAPABILITIES == ("executes_project_tool",)


def test_isolated_ruff_still_runs_in_untrusted_mode(tmp_path, monkeypatch):
    calls: list = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "[]", "")

    monkeypatch.setattr(ruff_cli.subprocess, "run", fake_run)
    with runtime_scope(_untrusted()):
        report = ruff_cli.run_check(
            ["ruff"],
            select="F401",
            path=tmp_path,
            cwd=tmp_path,
            gitignore_exclude_paths=[],
        )
    assert len(calls) == 1
    assert report.status == "ran"
    assert report.diagnostics == []


def test_module_launcher_ruff_gated_on_executes_project_tool(tmp_path, monkeypatch):
    """``python -m ruff`` resolves via interpreter site-packages: when the
    interpreter is the project's venv that executes project-installed
    code, so the module-launcher prefix gates on executes_project_tool
    even though --isolated kills config reads."""
    import sys

    calls: list = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "[]", "")

    monkeypatch.setattr(ruff_cli.subprocess, "run", fake_run)
    prefix = [sys.executable, "-P", "-m", "ruff"]
    with runtime_scope(_untrusted()):
        report = ruff_cli.run_check(
            prefix, select="F401", path=tmp_path, cwd=tmp_path,
            gitignore_exclude_paths=[],
        )
    assert calls == []
    assert report.status == "execution_error"
    assert "--allow-tool-execution executes_project_tool" in report.detail

    with runtime_scope(_untrusted({"executes_project_tool"})):
        report = ruff_cli.run_check(
            prefix, select="F401", path=tmp_path, cwd=tmp_path,
            gitignore_exclude_paths=[],
        )
    assert len(calls) == 1
    assert report.status == "ran"


def test_owned_ini_bandit_gated_on_module_launcher_provenance(tmp_path, monkeypatch):
    """Bandit reads no project config (owned --ini), but its -P module
    launcher resolves through interpreter site-packages, so in untrusted
    mode it is refused until executes_project_tool is allowed."""
    calls: list = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(bandit_adapter.subprocess, "run", fake_run)
    target = Path(tmp_path / "a.py")
    target.write_text("x = 1\n")
    with runtime_scope(_untrusted()):
        result = bandit_adapter._run_bandit([target], None)
    assert calls == []
    assert result.status.state == "error"
    assert "--allow-tool-execution executes_project_tool" in result.status.detail

    with runtime_scope(_untrusted({"executes_project_tool"})):
        result = bandit_adapter._run_bandit([target], None)
    assert len(calls) == 1
    assert result.status.state == "ok"


def test_pyflakes_gated_on_module_launcher_provenance(tmp_path, monkeypatch):
    calls: list = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(
        unused.importlib.util,
        "find_spec",
        lambda name: object() if name == "pyflakes" else None,
    )
    monkeypatch.setattr(unused.subprocess, "run", fake_run)
    with runtime_scope(_untrusted()):
        assert unused._try_pyflakes(tmp_path, "imports") is None
    assert calls == []

    with runtime_scope(_untrusted({"executes_project_tool"})):
        entries = unused._try_pyflakes(tmp_path, "imports")
    assert len(calls) == 1
    assert entries == []


def _write_importlinter_config(tmp_path: Path) -> None:
    (tmp_path / ".importlinter").write_text("[importlinter]\nroot_package=foo\n")


def test_untrusted_import_linter_refused_before_spawn(tmp_path, monkeypatch):
    _write_importlinter_config(tmp_path)
    calls: list = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "All contracts kept.", "")

    import amussis.languages.python.detectors.import_linter_adapter as adapter

    monkeypatch.setattr(
        adapter.shutil, "which", lambda _name, **_k: "/usr/bin/lint-imports"
    )
    monkeypatch.setattr(adapter.subprocess, "run", fake_run)
    with runtime_scope(_untrusted()):
        result = detect_with_import_linter_result(tmp_path)

    assert calls == []
    assert result.status.state == "refused"
    assert result.status.reason == "tool_execution_refused"
    coverage = result.status.coverage()
    assert coverage is not None
    assert coverage.status == "reduced"
    assert coverage.reason == "tool_execution_refused"
    assert "--allow-tool-execution reads_project_config" in coverage.remediation


def test_untrusted_import_linter_allowed_invokes_runner(tmp_path, monkeypatch):
    _write_importlinter_config(tmp_path)
    calls: list = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "All contracts kept.", "")

    import amussis.languages.python.detectors.import_linter_adapter as adapter

    monkeypatch.setattr(
        adapter.shutil, "which", lambda _name, **_k: "/usr/bin/lint-imports"
    )
    monkeypatch.setattr(adapter.subprocess, "run", fake_run)
    with runtime_scope(
        _untrusted({"reads_project_config", "executes_project_tool"})
    ):
        result = detect_with_import_linter_result(tmp_path)

    assert len(calls) == 1
    assert result.status.state == "ran"
    assert result.status.coverage() is None
