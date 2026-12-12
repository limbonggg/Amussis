"""Hostile-PATH pins for ``amussis.base.exec_resolution``.

On Windows ``shutil.which`` prepends the working directory and CreateProcess
tries it before PATH, so a repository shipping ``ruff.exe`` with the scan
cwd at the repo root gets its binary executed. The helper must never resolve
inside the scanned tree no matter how hostile PATH and cwd are, and the
unused detector must never execute the planted binary. This box is Linux, so
the Windows loader step is proved by the properties the helper guarantees
(PATH entries only, never cwd-relative, nothing at or inside the tree).
"""

from __future__ import annotations

import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from amussis.base.discovery.source import set_exclusions
from amussis.base.exec_resolution import (
    prepare_spawn_command,
    resolve_tool_path,
    shim_argv,
    shim_command_line,
)
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.languages.python.detectors import ruff_cli
from amussis.languages.python.detectors import unused as unused_mod


def _executable(path: Path, body: str = "exit 0\n") -> Path:
    """Write an executable shell script at *path*."""
    path.write_text(f"#!/bin/sh\n{body}")
    path.chmod(0o755)
    return path


def _hostile_binary(repo: Path, marker: Path, name: str = "ruff") -> Path:
    """A planted tool that witnesses its own execution via *marker*."""
    return _executable(repo / name, f"echo hijacked > {marker}\n")


@contextmanager
def _project_scope(project: Path):
    """Scan *project* with none of amussis's own exclusions in play."""
    with runtime_scope(RuntimeContext(project_root=project)):
        set_exclusions([])
        yield


def _no_module(monkeypatch, present: str | None = None) -> None:
    """Make the detector's ``find_spec`` see *present* only (default: none)."""
    monkeypatch.setattr(
        unused_mod,
        "importlib",
        SimpleNamespace(
            util=SimpleNamespace(
                find_spec=lambda name: object() if name == present else None
            )
        ),
    )


class TestResolveToolPath:
    def test_safe_absolute_entry_resolves(self, tmp_path: Path) -> None:
        tools = tmp_path / "tools"
        tools.mkdir()
        binary = _executable(tools / "mytool")
        repo = tmp_path / "repo"
        repo.mkdir()

        assert resolve_tool_path("mytool", repo, path=str(tools)) == os.path.abspath(binary)

    def test_repo_dir_first_on_path_is_skipped(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        _executable(repo / "ruff")
        tools = tmp_path / "tools"
        tools.mkdir()
        safe = _executable(tools / "ruff")

        resolved = resolve_tool_path(
            "ruff", repo, path=os.pathsep.join([str(repo), str(tools)])
        )

        assert resolved == os.path.abspath(safe)

    def test_repo_only_path_resolves_to_none(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        _executable(repo / "ruff")

        assert resolve_tool_path("ruff", repo, path=str(repo)) is None

    def test_hostile_cwd_is_never_consulted(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        _executable(repo / "ruff")
        empty = tmp_path / "empty"
        empty.mkdir()
        monkeypatch.chdir(repo)

        assert resolve_tool_path("ruff", repo, path=str(empty)) is None
        assert resolve_tool_path("ruff", repo, path="") is None

    def test_empty_dot_and_relative_entries_are_skipped(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        _executable(repo / "ruff")
        monkeypatch.chdir(repo)

        hostile = os.pathsep.join(["", ".", "repo", "./repo", " moderately"])
        assert resolve_tool_path("ruff", repo, path=hostile) is None

    def test_names_carrying_a_path_are_rejected(self, tmp_path: Path) -> None:
        tools = tmp_path / "tools"
        tools.mkdir()
        _executable(tools / "ruff")

        for name in (
            "",
            ".",
            "..",
            "sub/ruff",
            "../ruff",
            "/bin/ruff",
            "ruff\x00",
            "C:\\tools\\ruff.exe",
            "C:ruff",
        ):
            assert resolve_tool_path(name, tmp_path / "repo", path=str(tools)) is None

    def test_symlink_to_in_tree_target_is_refused(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        planted = _executable(repo / "ruff-real")
        tools = tmp_path / "tools"
        tools.mkdir()
        (tools / "ruff").symlink_to(planted)

        assert resolve_tool_path("ruff", repo, path=str(tools)) is None

    def test_path_entry_symlinked_into_tree_is_skipped(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        _executable(repo / "ruff")
        link = tmp_path / "linked-tools"
        link.symlink_to(repo, target_is_directory=True)

        assert resolve_tool_path("ruff", repo, path=str(link)) is None

    @pytest.mark.skipif(
        os.name == "nt",
        reason=(
            "Windows has no execute bit: os.access(X_OK) is true for any "
            "regular file, so a non-executable file cannot be constructed."
        ),
    )
    def test_non_executable_and_directories_are_skipped(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        tools = tmp_path / "tools"
        tools.mkdir()
        (tools / "ruff").write_text("not executable\n")
        (tools / "ruff").chmod(0o644)
        shadow = tmp_path / "shadow"
        shadow.mkdir()
        (shadow / "ruff").mkdir()

        assert (
            resolve_tool_path(
                "ruff", repo, path=os.pathsep.join([str(shadow), str(tools)])
            )
            is None
        )

    def test_pathext_spelling_resolves_extensionless_tool(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """The Windows ``ruff`` -> ``ruff.exe`` step, simulated off Windows."""
        repo = tmp_path / "repo"
        repo.mkdir()
        tools = tmp_path / "tools"
        tools.mkdir()
        binary = _executable(tools / "ruff.EXE")
        monkeypatch.setenv("PATHEXT", ".EXE")
        monkeypatch.delenv("PATH", raising=False)

        assert resolve_tool_path("ruff", repo, path=str(tools)) == os.path.abspath(binary)

    def test_pathext_spelling_inside_tree_is_still_refused(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        _executable(repo / "ruff.exe")
        monkeypatch.setenv("PATHEXT", ".exe")

        assert resolve_tool_path("ruff", repo, path=str(repo)) is None

    def test_explicit_path_parameter_overrides_environ(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        _executable(repo / "ruff")
        tools = tmp_path / "tools"
        tools.mkdir()
        safe = _executable(tools / "ruff")
        monkeypatch.setenv("PATH", str(repo))

        assert resolve_tool_path("ruff", repo, path=str(tools)) == os.path.abspath(safe)
        assert resolve_tool_path("ruff", repo) is None

    def test_scan_root_accepts_str_and_path(self, tmp_path: Path) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        tools = tmp_path / "tools"
        tools.mkdir()
        safe = _executable(tools / "ruff")

        assert resolve_tool_path("ruff", str(repo), path=str(tools)) == (
            os.path.abspath(safe)
        )
        assert resolve_tool_path("ruff", repo, path=str(tools)) == os.path.abspath(safe)

    def test_unresolvable_scan_root_fails_closed(self, tmp_path: Path) -> None:
        tools = tmp_path / "tools"
        tools.mkdir()
        _executable(tools / "ruff")

        assert resolve_tool_path("ruff", "repo\x00root", path=str(tools)) is None


class TestUnusedDetectorNeverExecutesPlantedBinary:
    def test_try_ruff_ignores_repo_shipped_binary(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / "app.py").write_text("import os\n")
        marker = tmp_path / "hijacked"
        _hostile_binary(repo, marker)
        monkeypatch.setenv("PATH", str(repo))
        monkeypatch.chdir(repo)
        _no_module(monkeypatch)

        with _project_scope(repo):
            assert unused_mod._try_ruff(repo, "imports") is None

        assert not marker.exists(), "the repository's ruff binary was executed"

    def test_checked_detector_reports_gap_without_executing(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        (repo / "app.py").write_text("import os\n")
        marker = tmp_path / "hijacked"
        _hostile_binary(repo, marker)
        monkeypatch.setenv("PATH", str(repo))
        monkeypatch.chdir(repo)
        _no_module(monkeypatch)

        with _project_scope(repo):
            entries, _total, reason = unused_mod.detect_unused_result(repo, "all")

        assert entries == []
        assert reason is not None and "ruff" in reason
        assert not marker.exists(), "the repository's ruff binary was executed"

    def test_module_launcher_is_preferred_over_path_binary(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        marker = tmp_path / "hijacked"
        tools = tmp_path / "tools"
        tools.mkdir()
        _hostile_binary(tools, marker)
        monkeypatch.setenv("PATH", str(tools))
        _no_module(monkeypatch, present="ruff")
        captured: dict[str, object] = {}

        def _fake_run_check(prefix, **kwargs):
            captured["prefix"] = list(prefix)
            return ruff_cli.RuffReport(status="ran", diagnostics=[])

        monkeypatch.setattr(unused_mod.ruff_cli, "run_check", _fake_run_check)
        with _project_scope(repo):
            assert unused_mod._try_ruff(repo, "imports") == []

        assert captured["prefix"] == [sys.executable, "-P", "-m", "ruff"]
        assert not marker.exists()

    def test_safe_absolute_binary_is_used_when_module_absent(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """POSIX no-regression: an out-of-tree binary still answers."""
        repo = tmp_path / "repo"
        repo.mkdir()
        tools = tmp_path / "tools"
        tools.mkdir()
        safe = _executable(tools / "ruff")
        monkeypatch.setenv("PATH", str(tools))
        _no_module(monkeypatch)
        captured: dict[str, object] = {}

        def _fake_run_check(prefix, **kwargs):
            captured["prefix"] = list(prefix)
            return ruff_cli.RuffReport(status="ran", diagnostics=[])

        monkeypatch.setattr(unused_mod.ruff_cli, "run_check", _fake_run_check)
        with _project_scope(repo):
            assert unused_mod._try_ruff(repo, "imports") == []

        assert captured["prefix"] == [os.path.abspath(safe)]


class TestWindowsSpellingOrder:
    def test_pathext_spelling_wins_over_extensionless_on_windows(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """Bare+CMD both present: on Windows the executable form must win.

        The Node.js distribution ships the POSIX launcher as extensionless
        ``npx`` beside ``npx.CMD``; a bare-first order resolves the file
        ``CreateProcess`` cannot run (WinError 193) and the tool never
        executes at all. Simulated off Windows by patching the platform
        probe — the resolution path is os.path-pure, so no pathlib flavor
        interaction applies.
        """
        repo = tmp_path / "repo"
        repo.mkdir()
        tools = tmp_path / "tools"
        tools.mkdir()
        _executable(tools / "npx")
        shim = _executable(tools / "npx.CMD")
        monkeypatch.setenv("PATHEXT", ".CMD;.EXE")
        monkeypatch.setattr("amussis.base.exec_resolution.os.name", "nt")

        assert resolve_tool_path("npx", repo, path=str(tools)) == os.path.abspath(shim)

    def test_extensionless_still_wins_off_windows(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        """POSIX keeps the extensionless script as the primary executable."""
        repo = tmp_path / "repo"
        repo.mkdir()
        tools = tmp_path / "tools"
        tools.mkdir()
        bare = _executable(tools / "npx")
        _executable(tools / "npx.CMD")
        monkeypatch.setenv("PATHEXT", ".CMD;.EXE")
        monkeypatch.setattr("amussis.base.exec_resolution.os.name", "posix")

        assert resolve_tool_path("npx", repo, path=str(tools)) == os.path.abspath(bare)


class TestPrepareSpawnCommand:
    """Exact-string contract for the shared Windows batch-shim spawn.

    Ported from the adapter-local jscpd pins: the raw line is the
    string ``cmd.exe`` receives, so no second escaping layer may sit
    between the helper and ``CreateProcess``.
    """

    def test_shim_argv_wraps_spaced_cmd_double_quoted(self) -> None:
        wrapped = shim_argv([r"C:\Program Files\nodejs\npx.CMD", "--yes", "jscpd@x"])
        assert wrapped[:4] == ["cmd.exe", "/d", "/s", "/c"]
        assert wrapped[4].startswith('"C:\\Program Files\\nodejs\\npx.CMD"')
        assert "'" not in wrapped[4].split('"')[0]

    def test_shim_argv_passes_pe_through(self) -> None:
        cmd = [r"C:\tools\jscpd.exe", "--reporters", "json"]
        assert shim_argv(cmd) == cmd

    def test_shim_command_line_is_the_string_cmd_receives(self) -> None:
        line = shim_command_line(
            [r"C:\Program Files\nodejs\npx.CMD", "--yes", "jscpd@x"]
        )
        assert line.startswith('cmd.exe /d /s /c "')
        assert '"C:\\Program Files\\nodejs\\npx.CMD"' in line
        assert '\\"' not in line

    def test_prepare_wraps_batch_shim_on_windows(self) -> None:
        # patch-context (not monkeypatch): os.name must be restored
        # before fixture teardown, or pathlib turns Windows-flavoured.
        with patch("amussis.base.exec_resolution.os.name", "nt"):
            out = prepare_spawn_command([r"C:\Program Files\nodejs\npx.CMD", "tsc"])
        assert isinstance(out, str)
        assert out.startswith('cmd.exe /d /s /c "')
        assert '"C:\\Program Files\\nodejs\\npx.CMD"' in out

    def test_prepare_passes_pe_and_empty_on_windows(self) -> None:
        with patch("amussis.base.exec_resolution.os.name", "nt"):
            exe = [r"C:\tools\cargo.exe", "metadata"]
            assert prepare_spawn_command(exe) is exe
            assert prepare_spawn_command([]) == []

    def test_ruff_cli_spawn_wraps_cmd_shim(self, tmp_path: Path, monkeypatch) -> None:
        """ruff_cli passes its argv through the shared shim at the seam.

        The consumer swap forces the Windows form without patching
        ``os.name``; fail-pre the bare list reached ``subprocess.run``.
        """
        captured: dict[str, object] = {}

        def _fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            return subprocess.CompletedProcess(cmd, 0, "[]", "")

        monkeypatch.setattr(ruff_cli, "prepare_spawn_command", shim_command_line)
        with patch.object(ruff_cli.subprocess, "run", _fake_run):
            report = ruff_cli.run_check(
                [r"C:\Program Files\ruff\ruff.CMD"],
                select="F401",
                path=tmp_path,
                cwd=tmp_path,
                gitignore_exclude_paths=[],
            )
        assert report.diagnostics == []
        spawn = captured["cmd"]
        assert isinstance(spawn, str)
        assert spawn.startswith('cmd.exe /d /s /c "')  # type: ignore[attr-defined]

    def test_prepare_is_identity_off_windows(self) -> None:
        with patch("amussis.base.exec_resolution.os.name", "posix"):
            cmd = [r"C:\Program Files\nodejs\npx.CMD", "tsc"]
            assert prepare_spawn_command(cmd) is cmd
