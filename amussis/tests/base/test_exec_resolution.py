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

import io
import os
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from amussis.base.discovery.source import set_exclusions
from amussis.base.exec_resolution import (
    UnsafeToolInvocationError,
    cmd_exe_path,
    prepare_spawn_command,
    resolve_tool_path,
    shim_argv,
    shim_argv_hazard,
    shim_command_line,
)
from amussis.base.process_runner import run_bounded, terminate_process_tree
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.languages.python.detectors import ruff_cli
from amussis.languages.python.detectors import unused as unused_mod


def _shim_prefix() -> str:
    """The expected shell prefix: system ``cmd.exe`` on Windows, bare elsewhere."""
    return subprocess.list2cmdline([cmd_exe_path(), "/d", "/s", "/c"]) + " "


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
        with patch("amussis.base.exec_resolution.os.name", "nt"):
            resolved = resolve_tool_path("npx", repo, path=str(tools))
        assert resolved == os.path.abspath(shim)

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
        with patch("amussis.base.exec_resolution.os.name", "posix"):
            resolved = resolve_tool_path("npx", repo, path=str(tools))
        assert resolved == os.path.abspath(bare)


class TestPrepareSpawnCommand:
    """Exact-string contract for the shared Windows batch-shim spawn.

    Ported from the adapter-local jscpd pins: the raw line is the
    string ``cmd.exe`` receives, so no second escaping layer may sit
    between the helper and ``CreateProcess``.
    """

    def test_shim_argv_wraps_spaced_cmd_double_quoted(self) -> None:
        wrapped = shim_argv([r"C:\Program Files\nodejs\npx.CMD", "--yes", "jscpd@x"])
        assert wrapped[:4] == [cmd_exe_path(), "/d", "/s", "/c"]
        assert wrapped[4].startswith('"C:\\Program Files\\nodejs\\npx.CMD"')
        assert "'" not in wrapped[4].split('"')[0]

    def test_shim_argv_passes_pe_through(self) -> None:
        cmd = [r"C:\tools\jscpd.exe", "--reporters", "json"]
        assert shim_argv(cmd) == cmd

    def test_shim_command_line_is_the_string_cmd_receives(self) -> None:
        line = shim_command_line(
            [r"C:\Program Files\nodejs\npx.CMD", "--yes", "jscpd@x"]
        )
        assert line.startswith(_shim_prefix() + '"')
        assert '"C:\\Program Files\\nodejs\\npx.CMD"' in line
        assert '\\"' not in line

    def test_prepare_wraps_batch_shim_on_windows(self) -> None:
        # patch-context (not monkeypatch): os.name must be restored
        # before fixture teardown, or pathlib turns Windows-flavoured.
        with patch("amussis.base.exec_resolution.os.name", "nt"):
            out = prepare_spawn_command([r"C:\Program Files\nodejs\npx.CMD", "tsc"])
        assert isinstance(out, str)
        assert out.startswith(_shim_prefix() + '"')
        assert '"C:\\Program Files\\nodejs\\npx.CMD"' in out

    def test_prepare_passes_pe_and_empty_on_windows(self) -> None:
        with patch("amussis.base.exec_resolution.os.name", "nt"):
            exe = [r"C:\tools\cargo.exe", "metadata"]
            assert prepare_spawn_command(exe) is exe
            assert prepare_spawn_command([]) == []

    def test_ruff_cli_spawn_wraps_cmd_shim(self, tmp_path: Path, monkeypatch) -> None:
        """The Ruff argv reaches the shared runner, which prepares its spawn.

        ``run_bounded`` owns spawn preparation internally. Capture its input,
        then pass the real argv through that preparation under the Windows
        branch; a raw path ending in ``.CMD`` must become a guarded command string,
        while Ruff's normal empty JSON result still decodes.
        """
        captured: dict[str, object] = {}

        def _fake_run(cmd, **kwargs):
            captured["cmd"] = cmd
            return subprocess.CompletedProcess(cmd, 0, "[]", "")

        monkeypatch.setattr(ruff_cli, "run_bounded", _fake_run)
        report = ruff_cli.run_check(
            [r"C:\Program Files\ruff\ruff.CMD"],
            select="F401",
            path=tmp_path,
            cwd=tmp_path,
            gitignore_exclude_paths=[],
        )
        assert report.diagnostics == []
        raw = captured["cmd"]
        assert isinstance(raw, list)
        with patch("amussis.base.exec_resolution.os.name", "nt"):
            spawn = prepare_spawn_command(raw)
        assert isinstance(spawn, str)
        assert spawn.startswith(_shim_prefix() + '"')

    def test_prepare_is_identity_off_windows(self) -> None:
        with patch("amussis.base.exec_resolution.os.name", "posix"):
            cmd = [r"C:\Program Files\nodejs\npx.CMD", "tsc"]
            assert prepare_spawn_command(cmd) is cmd

    @pytest.mark.parametrize(
        "metachar",
        ["&", "|", "<", ">", "^", "%", "!", '"', "\r", "\n", "\x1b"],
    )
    def test_prepare_refuses_batch_shim_with_cmd_metacharacters(
        self, metachar: str
    ) -> None:
        argv = [
            r"C:\Program Files\nodejs\npx.CMD",
            "--project",
            f"C:\\repo\\a{metachar}b\\tsconfig.json",
        ]
        with patch("amussis.base.exec_resolution.os.name", "nt"):
            with pytest.raises(
                UnsafeToolInvocationError, match=r"argv\[2\].*cmd\.exe"
            ):
                prepare_spawn_command(argv)

    def test_prepare_refuses_metacharacter_in_shim_path(self) -> None:
        with patch("amussis.base.exec_resolution.os.name", "nt"):
            with pytest.raises(UnsafeToolInvocationError, match=r"argv\[0\]"):
                prepare_spawn_command([r"C:\tools\a&b\npx.CMD", "tsc"])

    @pytest.mark.parametrize("separator", [" ", "\t"])
    @pytest.mark.parametrize("metachar", ["&", "|", "<", ">", "^", ";", ",", "="])
    def test_prepare_allows_operator_metacharacter_in_quoted_argument(
        self, separator: str, metachar: str
    ) -> None:
        quoted_arg = (
            rf"C:\Users\John{separator}{metachar}{separator}Jane\tsconfig.json"
        )
        argv = [
            r"C:\Program Files\nodejs\npx.CMD",
            "--project",
            quoted_arg,
        ]
        with patch("amussis.base.exec_resolution.os.name", "nt"):
            out = prepare_spawn_command(argv)
        assert isinstance(out, str)
        assert f'"{quoted_arg}"' in out

    @pytest.mark.parametrize("metachar", ["%", "!", '"', "\r", "\n", "\x07", "\x7f"])
    def test_prepare_refuses_always_unsafe_metacharacter_when_quoted(
        self, metachar: str
    ) -> None:
        argv = [
            r"C:\Program Files\nodejs\npx.CMD",
            "--project",
            rf"C:\Users\John Doe\a{metachar}b\tsconfig.json",
        ]
        with patch("amussis.base.exec_resolution.os.name", "nt"):
            with pytest.raises(
                UnsafeToolInvocationError, match=r"argv\[2\].*cmd\.exe"
            ):
                prepare_spawn_command(argv)

    @pytest.mark.parametrize(
        "arg", ["--log-level=none", "a=b", "a,b", "a;b", r"C:\repo\a,b\tsconfig.json"]
    )
    def test_prepare_quotes_batch_delimiter_argument_without_spaces(
        self, arg: str
    ) -> None:
        argv = [r"C:\Program Files\nodejs\npx.CMD", arg]
        with patch("amussis.base.exec_resolution.os.name", "nt"):
            out = prepare_spawn_command(argv)
        assert isinstance(out, str)
        assert f'"{arg}"' in out
        assert shim_argv_hazard(argv) is None
        wrapped = shim_argv(argv)
        assert wrapped[4].endswith(f'"{arg}"')

    @pytest.mark.parametrize(
        "arg",
        [
            r"C:\repo\pkg(1)\tsconfig.json",
            "a(b)c",
            "prog(foo)",
            "a(b",
            "a)b",
            r"C:\Program Files (x86)\tsconfig.json",
        ],
    )
    def test_prepare_quotes_parenthesis_arguments(self, arg: str) -> None:
        argv = [r"C:\Program Files\nodejs\npx.CMD", arg]
        with patch("amussis.base.exec_resolution.os.name", "nt"):
            out = prepare_spawn_command(argv)
        assert isinstance(out, str)
        assert f' "{arg}"' in out
        assert out.count(arg) == 1
        assert shim_argv_hazard(argv) is None
        line = shim_command_line(argv)
        assert f' "{arg}"' in line
        assert line.count(arg) == 1
        payload = shim_argv(argv)[4]
        assert f' "{arg}"' in payload
        assert payload.count(arg) == 1

    def test_shim_command_line_allows_spaced_ampersand_path(self) -> None:
        line = shim_command_line(
            [
                r"C:\Program Files\nodejs\npx.CMD",
                r"C:\Users\John & Jane\project\tsconfig.json",
            ]
        )
        assert r'"C:\Users\John & Jane\project\tsconfig.json"' in line

    def test_prepare_windows_pe_argv_with_metacharacters_passes_through(
        self,
    ) -> None:
        # CreateProcess does not parse arguments for a PE image: only the
        # cmd.exe-mediated batch shim is refused.
        with patch("amussis.base.exec_resolution.os.name", "nt"):
            exe = [r"C:\tools\cargo.exe", "--config", "a&b"]
            assert prepare_spawn_command(exe) is exe

    def test_prepare_benign_batch_shim_still_wraps(self) -> None:
        argv = [r"C:\Program Files\nodejs\npx.CMD", "--yes", "jscpd@5.4.3"]
        with patch("amussis.base.exec_resolution.os.name", "nt"):
            out = prepare_spawn_command(argv)
        assert isinstance(out, str)
        assert out.startswith(_shim_prefix() + '"')

    def test_prepare_posix_argv_with_metacharacters_unchanged(self) -> None:
        argv = [r"C:\Program Files\nodejs\npx.CMD", "--project", r"C:\repo\a&b"]
        with patch("amussis.base.exec_resolution.os.name", "posix"):
            assert prepare_spawn_command(argv) is argv

    def test_shim_argv_refuses_cmd_metacharacters(self) -> None:
        with pytest.raises(UnsafeToolInvocationError, match="cmd.exe metacharacter"):
            shim_argv([r"C:\Program Files\nodejs\npx.CMD", "a&calc"])

    def test_shim_command_line_refuses_cmd_metacharacters(self) -> None:
        with pytest.raises(UnsafeToolInvocationError, match="cmd.exe metacharacter"):
            shim_command_line([r"C:\Program Files\nodejs\npx.CMD", "a&calc"])

    def test_embedded_quote_is_refused_before_quoting(self) -> None:
        argv = [r"C:\Program Files\nodejs\npx.CMD", 'say"hi']
        assert shim_argv_hazard(argv) == (1, '"')
        with pytest.raises(UnsafeToolInvocationError, match="argv\\[1\\]"):
            shim_command_line(argv)


class TestCmdExeResolution:
    """The batch shim's shell is the system cmd.exe on Windows, never cwd."""

    def test_windows_prefers_absolute_comspec(self, monkeypatch) -> None:
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setenv("COMSPEC", r"C:\Windows\System32\cmd.exe")
        assert cmd_exe_path() == r"C:\Windows\System32\cmd.exe"

    def test_windows_relative_comspec_falls_back_to_system_root(
        self, monkeypatch
    ) -> None:
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setenv("COMSPEC", "cmd.exe")
        monkeypatch.setenv("SystemRoot", r"C:\WinNT")
        assert cmd_exe_path() == r"C:\WinNT\System32\cmd.exe"

    def test_windows_missing_environment_uses_default_system_root(
        self, monkeypatch
    ) -> None:
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.delenv("COMSPEC", raising=False)
        monkeypatch.delenv("SystemRoot", raising=False)
        assert cmd_exe_path() == r"C:\Windows\System32\cmd.exe"

    def test_posix_keeps_the_bare_name(self, monkeypatch) -> None:
        monkeypatch.setattr(sys, "platform", "linux")
        monkeypatch.setenv("COMSPEC", r"C:\Windows\System32\cmd.exe")
        assert cmd_exe_path() == "cmd.exe"

    def test_windows_shim_line_names_the_system_shell_not_cwd(
        self, monkeypatch
    ) -> None:
        """Regression: the shell token is the system path, not ``cmd.exe``."""
        monkeypatch.setattr(sys, "platform", "win32")
        monkeypatch.setenv("COMSPEC", r"C:\Windows\System32\cmd.exe")
        line = shim_command_line([r"C:\tools\npx.CMD", "--yes"])
        assert line.startswith(r"C:\Windows\System32\cmd.exe /d /s /c ")
        assert shim_argv([r"C:\tools\npx.CMD", "--yes"])[:4] == [
            r"C:\Windows\System32\cmd.exe",
            "/d",
            "/s",
            "/c",
        ]


class TestRunBounded:
    """The shared bounded runner: caps, timeout tree-kill, scrubbed env."""

    def test_caps_both_streams_and_flags_truncation(self) -> None:
        result = run_bounded(
            [
                sys.executable,
                "-P",
                "-c",
                "import sys; sys.stdout.write('x' * 100000); "
                "sys.stderr.write('y' * 50000)",
            ],
            timeout=15,
            max_output_bytes=1024,
        )

        assert result.returncode == 0
        assert result.stdout == "x" * 1024
        assert result.stderr == "y" * 1024
        assert result.output_truncated
        assert result.stderr_truncated
        assert result.truncated

    def test_small_output_is_not_truncated(self) -> None:
        result = run_bounded(
            [sys.executable, "-P", "-c", "print('ok')"], timeout=10
        )

        assert result.returncode == 0
        assert result.stdout == "ok\n"
        assert result.stderr == ""
        assert not result.truncated

    def test_crlf_and_cr_output_is_normalized_to_lf(self) -> None:
        # Explicit CRLF/CR bytes on any host: text-mode subprocess.run
        # (universal newlines) is the contract every migrated caller
        # was written against, so parsers must see LF line endings
        # even when a Windows child emits CRLF.
        code = (
            "import sys; sys.stdout.buffer.write(b'ok\\r\\nnext\\rthird\\n'); "
            "sys.stderr.buffer.write(b'err\\r\\n')"
        )
        result = run_bounded(
            [sys.executable, "-P", "-c", code], timeout=10
        )

        assert result.returncode == 0
        assert result.stdout == "ok\nnext\nthird\n"
        assert result.stderr == "err\n"
        assert not result.truncated

    def test_nonzero_returncode_preserved_and_check_raises(self) -> None:
        cmd = [
            sys.executable,
            "-P",
            "-c",
            "import sys; sys.stderr.write('boom'); sys.exit(3)",
        ]

        result = run_bounded(cmd, timeout=10)
        assert result.returncode == 3
        assert result.stderr == "boom"

        with pytest.raises(subprocess.CalledProcessError) as excinfo:
            run_bounded(cmd, timeout=10, check=True)
        assert excinfo.value.returncode == 3
        assert excinfo.value.stderr == "boom"

    def test_missing_executable_raises_oserror(self) -> None:
        with pytest.raises(FileNotFoundError):
            run_bounded(["/nonexistent/amussis-no-such-tool"], timeout=5)

    def test_child_env_anchor_never_reaches_child(self, monkeypatch) -> None:
        monkeypatch.setenv("AMUSSIS_REVIEW_ANCHOR_KEY", "secret")

        result = run_bounded(
            [
                sys.executable,
                "-P",
                "-c",
                "import os; print(os.environ.get('AMUSSIS_REVIEW_ANCHOR_KEY'))",
            ],
            timeout=10,
        )
        assert result.stdout.strip() == "None"

        result = run_bounded(
            [
                sys.executable,
                "-P",
                "-c",
                "import os; print(os.environ.get('AMUSSIS_REVIEW_ANCHOR_KEY'))",
            ],
            timeout=10,
            env={"AMUSSIS_REVIEW_ANCHOR_KEY": "evil"},
        )
        assert result.stdout.strip() == "None"

    @pytest.mark.skipif(os.name == "nt", reason="POSIX process-group kill")
    def test_timeout_kills_child_process(self, tmp_path: Path) -> None:
        marker = tmp_path / "child-alive"
        script = tmp_path / "parent.py"
        script.write_text(
            "import subprocess, sys, time\n"
            "subprocess.Popen([sys.executable, '-P', '-c', "
            "'import sys, time; time.sleep(2); "
            "open(sys.argv[1], \"w\").write(\"alive\")', sys.argv[1]])\n"
            "time.sleep(30)\n"
        )

        with pytest.raises(subprocess.TimeoutExpired):
            run_bounded(
                [sys.executable, "-P", str(script), str(marker)], timeout=1
            )

        # The child would write the marker at ~2s if it survived the
        # parent's timeout kill; well past that point it must be absent.
        time.sleep(2.5)
        assert not marker.exists()

    def test_scan_deadline_exhausted_refuses_before_spawn(self, tmp_path: Path) -> None:
        marker = tmp_path / "spawned"
        code = f"open({str(marker)!r}, 'w').write('spawned')"
        runtime = RuntimeContext(
            project_root=tmp_path,
            child_process_deadline=time.monotonic() - 1,
        )
        with runtime_scope(runtime):
            with pytest.raises(subprocess.TimeoutExpired):
                run_bounded([sys.executable, "-P", "-c", code], timeout=10)
        assert not marker.exists()

    def test_scan_deadline_caps_effective_timeout(self, tmp_path: Path) -> None:
        runtime = RuntimeContext(
            project_root=tmp_path,
            child_process_deadline=time.monotonic() + 0.3,
        )
        started = time.monotonic()
        with runtime_scope(runtime):
            with pytest.raises(subprocess.TimeoutExpired):
                run_bounded(
                    [sys.executable, "-P", "-c", "import time; time.sleep(30)"],
                    timeout=30,
                )
        assert time.monotonic() - started < 5

    def test_stdin_text_is_fed_to_child(self) -> None:
        code = (
            "import sys; data = sys.stdin.read(); "
            "sys.stdout.write(data.upper() + '|' + str(len(data)))"
        )
        result = run_bounded(
            [sys.executable, "-P", "-c", code],
            input="hello\nworld",
            timeout=10,
        )
        assert result.returncode == 0
        assert result.stdout == "HELLO\nWORLD|11"

    def test_stdin_oversized_input_refused_before_spawn(self, tmp_path: Path) -> None:
        marker = tmp_path / "spawned"
        code = f"open({str(marker)!r}, 'w').write('spawned')"
        with pytest.raises(ValueError, match="input"):
            run_bounded(
                [sys.executable, "-P", "-c", code],
                input="x" * 100,
                max_input_bytes=10,
                timeout=10,
            )
        assert not marker.exists()
        with pytest.raises(ValueError, match="input"):
            run_bounded(
                [sys.executable, "-P", "-c", code],
                input=b"x" * 100,
                max_input_bytes=10,
                timeout=10,
            )
        assert not marker.exists()
        # Multibyte text: 6 chars encode to 12 utf-8 bytes > cap 10.
        with pytest.raises(ValueError, match="input"):
            run_bounded(
                [sys.executable, "-P", "-c", code],
                input="é" * 6,
                max_input_bytes=10,
                timeout=10,
            )
        assert not marker.exists()

    @pytest.mark.skipif(os.name == "nt", reason="POSIX process-group kill")
    def test_stdin_timeout_kills_tree_after_delivering_input(
        self, tmp_path: Path
    ) -> None:
        received = tmp_path / "received"
        grandchild_marker = tmp_path / "grandchild-alive"
        script = tmp_path / "parent.py"
        script.write_text(
            "import subprocess, sys, time\n"
            "data = sys.stdin.read()\n"
            "open(sys.argv[1], 'w').write(data)\n"
            "subprocess.Popen([sys.executable, '-P', '-c', "
            "'import sys, time; time.sleep(2); "
            "open(sys.argv[1], \"w\").write(\"alive\")', sys.argv[2]])\n"
            "time.sleep(30)\n"
        )
        with pytest.raises(subprocess.TimeoutExpired):
            run_bounded(
                [sys.executable, "-P", str(script), str(received), str(grandchild_marker)],
                input="fed-stdin",
                timeout=2,
            )
        assert received.read_text() == "fed-stdin"
        time.sleep(2.5)
        assert not grandchild_marker.exists()

    def test_shell_true_is_refused(self) -> None:
        with pytest.raises(ValueError, match="shell"):
            run_bounded("echo hi", shell=True)

    def test_unsafe_batch_shim_argv_is_refused_before_spawn(self) -> None:
        argv = [
            r"C:\tools\nodejs\npx.CMD",
            "--project",
            r"C:\repo\a&b\tsconfig.json",
        ]
        with (
            patch("amussis.base.exec_resolution.os.name", "nt"),
            patch("amussis.base.process_runner.subprocess.Popen") as popen,
            pytest.raises(
                UnsafeToolInvocationError, match=r"argv\[2\].*cmd\.exe"
            ),
        ):
            run_bounded(argv, timeout=5)
        popen.assert_not_called()

    def test_binary_capture_preserves_raw_bytes(self) -> None:
        code = (
            "import sys; sys.stdout.buffer.write(b'\\xff\\xfe\\r\\nok\\x00end'); "
            "sys.stdout.buffer.flush(); "
            "sys.stderr.buffer.write(b'\\x80err\\rsecond'); "
            "sys.stderr.buffer.flush()"
        )
        result = run_bounded(
            [sys.executable, "-P", "-c", code], timeout=10, text=False
        )

        assert result.returncode == 0
        assert result.stdout == b"\xff\xfe\r\nok\x00end"
        assert result.stderr == b"\x80err\rsecond"
        assert not result.truncated

    def test_binary_capture_caps_and_flags(self) -> None:
        code = (
            "import sys; sys.stdout.buffer.write(bytes([255]) * 10); "
            "sys.stderr.buffer.write(bytes([254]) * 3)"
        )
        result = run_bounded(
            [sys.executable, "-P", "-c", code],
            timeout=10, text=False, max_output_bytes=4,
        )

        assert result.returncode == 0
        assert result.stdout == b"\xff" * 4
        assert result.stderr == b"\xfe" * 3
        assert result.output_truncated
        assert not result.stderr_truncated
        assert result.truncated

    def test_binary_timeout_carries_raw_partial_bytes(self) -> None:
        code = (
            "import sys, time; "
            "sys.stdout.buffer.write(b'\\xffpartial'); sys.stdout.buffer.flush(); "
            "sys.stderr.buffer.write(b'\\xfeerr'); sys.stderr.buffer.flush(); "
            "time.sleep(30)"
        )
        with pytest.raises(subprocess.TimeoutExpired) as excinfo:
            run_bounded(
                [sys.executable, "-P", "-c", code], timeout=2, text=False
            )

        assert excinfo.value.output == b"\xffpartial"
        assert excinfo.value.stderr == b"\xfeerr"
        assert excinfo.value.output_truncated is False
        assert excinfo.value.stderr_truncated is False

    def test_binary_check_failure_carries_raw_bytes(self) -> None:
        code = (
            "import sys; sys.stdout.buffer.write(b'\\xffout'); "
            "sys.stdout.buffer.flush(); "
            "sys.stderr.buffer.write(b'\\xfeerr'); sys.stderr.buffer.flush(); "
            "sys.exit(3)"
        )
        with pytest.raises(subprocess.CalledProcessError) as excinfo:
            run_bounded(
                [sys.executable, "-P", "-c", code],
                timeout=10, text=False, check=True,
            )

        assert excinfo.value.returncode == 3
        assert excinfo.value.output == b"\xffout"
        assert excinfo.value.stderr == b"\xfeerr"

    def test_no_capture_inherits_live_streams_and_scrubs_env(
        self, capfd, monkeypatch
    ) -> None:
        monkeypatch.setenv("AMUSSIS_REVIEW_ANCHOR_KEY", "secret")
        code = (
            "import os, sys; print('live-out'); "
            "print(os.environ.get('AMUSSIS_REVIEW_ANCHOR_KEY')); "
            "print('live-err', file=sys.stderr)"
        )
        result = run_bounded(
            [sys.executable, "-P", "-c", code],
            timeout=10, capture_output=False,
        )
        captured = capfd.readouterr()

        assert captured.out.replace("\r\n", "\n") == "live-out\nNone\n"
        assert captured.err.replace("\r\n", "\n") == "live-err\n"
        assert result.returncode == 0
        assert result.stdout is None
        assert result.stderr is None
        assert not result.truncated

    def test_no_capture_stdin_input_fed_and_oversized_refused(
        self, capfd, tmp_path: Path
    ) -> None:
        code = "import sys; sys.stdout.write(sys.stdin.read().upper())"
        result = run_bounded(
            [sys.executable, "-P", "-c", code],
            timeout=10, capture_output=False, input="fed-in",
        )
        assert result.stdout is None
        assert capfd.readouterr().out == "FED-IN"

        marker = tmp_path / "spawned"
        spawned_code = f"open({str(marker)!r}, 'w').write('spawned')"
        with pytest.raises(ValueError, match="input"):
            run_bounded(
                [sys.executable, "-P", "-c", spawned_code],
                timeout=10, capture_output=False,
                input="x" * 100, max_input_bytes=10,
            )
        assert not marker.exists()

    def test_no_capture_check_failure_has_none_streams(self, capfd) -> None:
        code = "import sys; sys.stderr.write('boom'); sys.exit(3)"
        with pytest.raises(subprocess.CalledProcessError) as excinfo:
            run_bounded(
                [sys.executable, "-P", "-c", code],
                timeout=10, capture_output=False, check=True,
            )

        assert excinfo.value.returncode == 3
        assert excinfo.value.output is None
        assert excinfo.value.stderr is None
        assert capfd.readouterr().err == "boom"

    def test_no_capture_timeout_has_none_streams(self, capfd) -> None:
        code = "import time; print('live-partial', flush=True); time.sleep(30)"
        with pytest.raises(subprocess.TimeoutExpired) as excinfo:
            run_bounded(
                [sys.executable, "-P", "-c", code],
                timeout=2, capture_output=False,
            )

        assert excinfo.value.output is None
        assert excinfo.value.stderr is None
        assert capfd.readouterr().out.replace("\r\n", "\n") == "live-partial\n"

    def test_unfinished_drain_flags_stream_truncated(self) -> None:
        # Deterministic: the reader returns one chunk, then blocks
        # before EOF until released after the assertions, and close()
        # does not unblock it, so it is still alive after the grace
        # path — its already-read bytes must survive, flagged.
        class BlockingStream:
            def __init__(self) -> None:
                self.released = threading.Event()
                self.parked = threading.Event()
                self.calls = 0

            def read(self, size: int = -1) -> bytes:
                self.calls += 1
                if self.calls == 1:
                    return b"partial"
                self.parked.set()
                self.released.wait()
                return b""

            def close(self) -> None:
                pass

        class FakeProc:
            def __init__(self, stream: BlockingStream) -> None:
                self.stdout = stream
                self.stderr = io.BytesIO(b"err-data")
                self.stdin = None
                self.pid = 4242
                self.returncode = 0

            def wait(self, timeout=None) -> int:
                # Return only once the reader thread is parked in its
                # second read, i.e. after the first chunk is published;
                # the grace joins then deterministically expire.
                self.stdout.parked.wait(timeout=10)
                return 0

        stream = BlockingStream()
        try:
            with (
                patch("amussis.base.process_runner._DRAIN_GRACE_SECONDS", 0.05),
                patch(
                    "amussis.base.process_runner.subprocess.Popen",
                    return_value=FakeProc(stream),
                ),
            ):
                result = run_bounded(["fake-tool"], timeout=5)
        finally:
            stream.released.set()

        assert result.returncode == 0
        assert result.stdout == "partial"
        assert result.output_truncated
        assert result.truncated
        assert result.stderr == "err-data"
        assert not result.stderr_truncated


class TestTerminateProcessTreeWindows:
    """Windows termination resolves taskkill outside the scanned tree."""

    class _Proc:
        pid = 4242
        returncode = None

        def __init__(self) -> None:
            self.killed = False

        def kill(self) -> None:
            self.killed = True

    def test_taskkill_is_resolved_outside_root(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        tools = tmp_path / "tools"
        tools.mkdir()
        _executable(tools / "taskkill")
        monkeypatch.setenv("PATH", str(tools))
        monkeypatch.delenv("PATHEXT", raising=False)
        calls: list = []

        class Killer:
            def communicate(self, timeout=None):
                calls.append(("communicate", timeout))
                return "", ""

            def kill(self) -> None:
                calls.append(("killer-kill",))

            def wait(self, timeout=None) -> int:
                calls.append(("killer-wait", timeout))
                return 0

        def fake_popen(cmd, **kwargs):
            calls.append(("popen", cmd, kwargs))
            return Killer()

        proc = self._Proc()
        with (
            patch("amussis.base.process_runner.os.name", "nt"),
            patch(
                "amussis.base.process_runner.subprocess.Popen",
                side_effect=fake_popen,
            ),
        ):
            terminate_process_tree(proc, scan_root=repo)

        popen_calls = [c for c in calls if c[0] == "popen"]
        assert len(popen_calls) == 1
        argv = popen_calls[0][1]
        assert argv[0] == os.path.abspath(tools / "taskkill")
        assert argv[1:] == ["/PID", "4242", "/T", "/F"]
        assert proc.killed is True

    def test_in_tree_taskkill_is_never_used(
        self, tmp_path: Path, monkeypatch
    ) -> None:
        repo = tmp_path / "repo"
        repo.mkdir()
        _executable(repo / "taskkill")
        monkeypatch.setenv("PATH", str(repo))
        monkeypatch.delenv("PATHEXT", raising=False)
        calls: list = []

        def fake_popen(cmd, **kwargs):
            calls.append(cmd)
            raise AssertionError("taskkill spawn attempted")

        proc = self._Proc()
        with (
            patch("amussis.base.process_runner.os.name", "nt"),
            patch(
                "amussis.base.process_runner.subprocess.Popen",
                side_effect=fake_popen,
            ),
        ):
            terminate_process_tree(proc, scan_root=repo)

        assert calls == []
        assert proc.killed is True

    def test_run_bounded_timeout_kill_root_follows_child_cwd(
        self, tmp_path: Path
    ) -> None:
        # Fake resolution/spawn only: no planted executable runs. The
        # kill root must be the explicit child cwd when scan_root is
        # omitted, falling back to the process cwd when both are.
        explicit_cwd = tmp_path / "child-cwd"
        explicit_cwd.mkdir()
        roots: list = []

        class Killer:
            def communicate(self, timeout=None):
                return "", ""

            def kill(self) -> None:
                pass

            def wait(self, timeout=None) -> int:
                return 0

        class Child:
            pid = 4242

            def __init__(self) -> None:
                self.stdout = io.BytesIO(b"out")
                self.stderr = io.BytesIO(b"err")
                self.stdin = None
                self.returncode = None

            def wait(self, timeout=None) -> int:
                if self.returncode is None:
                    raise subprocess.TimeoutExpired(["fake-tool"], timeout)
                return self.returncode

            def kill(self) -> None:
                self.returncode = -9

        def fake_resolve(tool, root):
            roots.append((tool, root))
            return "/fake/taskkill.exe"

        def fake_popen(cmd, **kwargs):
            if cmd[0] == "/fake/taskkill.exe":
                return Killer()
            return Child()

        here = os.getcwd()
        with (
            patch("amussis.base.process_runner.os.name", "nt"),
            patch(
                "amussis.base.process_runner.resolve_tool_path",
                side_effect=fake_resolve,
            ),
            patch(
                "amussis.base.process_runner.subprocess.Popen",
                side_effect=fake_popen,
            ),
        ):
            with pytest.raises(subprocess.TimeoutExpired) as excinfo:
                run_bounded(["fake-tool"], timeout=5, cwd=explicit_cwd)
            assert excinfo.value.output == "out"
            with pytest.raises(subprocess.TimeoutExpired):
                run_bounded(["fake-tool"], timeout=5)

        assert roots == [("taskkill", explicit_cwd), ("taskkill", here)]
