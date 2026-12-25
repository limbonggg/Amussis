"""Tests for amussis.languages.typescript.detectors.unused — unused declaration detection.

Compiler integration cases run when tsc is on PATH; unit cases cover discovery
and failure handling without requiring Node.
"""

import hashlib
import json
import os
import stat
import subprocess
import tempfile
import threading
from pathlib import Path

import pytest

import amussis.languages.typescript.detectors.unused as ts_unused_mod
from amussis.base.exception_sets import CommandError
from amussis.base.exec_resolution import cmd_exe_path
from amussis.base.process_runner import DEFAULT_MAX_OUTPUT_BYTES, BoundedCompletedProcess
from amussis.languages.typescript.detectors.unused import (
    TS6133_RE,
    TS6192_RE,
    _categorize_unused,
    detect_unused,
)


@pytest.fixture(autouse=True)
def _root(tmp_path, set_project_root):
    """Point PROJECT_ROOT at the tmp directory via RuntimeContext."""


def _write(tmp_path: Path, name: str, content: str) -> Path:
    p = tmp_path / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)
    return p


def _tree_snapshot(root: Path) -> dict[str, tuple[object, ...]]:
    """Capture every path, mode, directory mtime and file checksum under *root*."""
    snapshot: dict[str, tuple[object, ...]] = {}
    root_stat = root.stat()
    snapshot["."] = (
        "dir",
        root_stat.st_mtime_ns,
        stat.S_IMODE(root_stat.st_mode),
    )
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        filenames.sort()
        current = Path(dirpath)
        for name in dirnames:
            entry = current / name
            entry_stat = entry.stat()
            snapshot[entry.relative_to(root).as_posix()] = (
                "dir",
                entry_stat.st_mtime_ns,
                stat.S_IMODE(entry_stat.st_mode),
            )
        for name in filenames:
            entry = current / name
            entry_stat = entry.stat()
            snapshot[entry.relative_to(root).as_posix()] = (
                "file",
                entry_stat.st_mtime_ns,
                stat.S_IMODE(entry_stat.st_mode),
                hashlib.sha256(entry.read_bytes()).hexdigest(),
            )
    return snapshot


class TestErrorRegex:
    def test_ts6133_matches(self):
        """TS6133_RE matches the tsc unused variable error format."""

        line = "src/utils.ts(15,7): error TS6133: 'unusedVar' is declared but its value is never read."
        m = TS6133_RE.match(line)
        assert m is not None
        assert m.group(1) == "src/utils.ts"
        assert m.group(2) == "15"
        assert m.group(3) == "7"
        assert m.group(4) == "unusedVar"

    def test_ts6133_no_match_on_other_errors(self):
        """TS6133_RE does not match other tsc errors."""

        line = "src/utils.ts(15,7): error TS2304: Cannot find name 'foo'."
        m = TS6133_RE.match(line)
        assert m is None

    def test_ts6192_matches(self):
        """TS6192_RE matches the tsc all-imports-unused error format."""

        line = "src/app.ts(1,1): error TS6192: All imports in import declaration are unused."
        m = TS6192_RE.match(line)
        assert m is not None
        assert m.group(1) == "src/app.ts"
        assert m.group(2) == "1"

    def test_ts6192_no_match_on_other(self):
        """TS6192_RE does not match non-6192 lines."""

        line = "src/app.ts(1,1): error TS6133: 'x' is declared but its value is never read."
        m = TS6192_RE.match(line)
        assert m is None


class TestCategorizeUnused:
    def test_import_line(self, tmp_path):
        """Lines starting with 'import' are categorized as imports."""

        _write(tmp_path, "app.ts", "import { foo } from './utils';\nconst x = foo();\n")
        result = _categorize_unused(str(tmp_path / "app.ts"), 1)
        assert result == "imports"

    def test_const_line(self, tmp_path):
        """Lines starting with 'const' are categorized as vars."""

        _write(
            tmp_path, "app.ts", "import { foo } from './utils';\nconst unused = 42;\n"
        )
        result = _categorize_unused(str(tmp_path / "app.ts"), 2)
        assert result == "vars"

    def test_let_line(self, tmp_path):
        """Lines starting with 'let' are categorized as vars."""

        _write(tmp_path, "app.ts", "let unused = 42;\n")
        result = _categorize_unused(str(tmp_path / "app.ts"), 1)
        assert result == "vars"

    def test_function_line(self, tmp_path):
        """Lines starting with 'function' are categorized as vars."""

        _write(tmp_path, "app.ts", "function unused() {}\n")
        result = _categorize_unused(str(tmp_path / "app.ts"), 1)
        assert result == "vars"

    def test_multiline_import(self, tmp_path):
        """Names within multi-line import blocks are categorized as imports."""

        _write(tmp_path, "app.ts", ("import {\n  foo,\n  bar,\n} from './utils';\n"))
        result = _categorize_unused(str(tmp_path / "app.ts"), 3)
        assert result == "imports"

    def test_nonexistent_file_defaults_imports(self, tmp_path):
        """Nonexistent file defaults to 'imports' for safety."""

        result = _categorize_unused(str(tmp_path / "nonexistent.ts"), 1)
        assert result == "imports"

    def test_export_const_is_vars(self, tmp_path):
        """Lines starting with 'export const' are categorized as vars."""

        _write(tmp_path, "app.ts", "export const unused = 42;\n")
        result = _categorize_unused(str(tmp_path / "app.ts"), 1)
        assert result == "vars"


class TestDenoFallback:
    def test_run_tsc_unused_check_uses_fixed_command(self, tmp_path, monkeypatch):
        class _Result:
            returncode = 0
            stdout = ""
            stderr = ""

        recorded: dict[str, object] = {}
        npx_path = "/opt/homebrew/bin/npx"

        def _fake_run(*args, **kwargs):
            recorded["args"] = args[0]
            recorded["cwd"] = kwargs["cwd"]
            recorded["timeout"] = kwargs["timeout"]
            return _Result()

        monkeypatch.setattr(ts_unused_mod, "resolve_tool_path", lambda *_a, **_k: npx_path)
        monkeypatch.setattr(ts_unused_mod, "run_bounded", _fake_run)
        tsconfig = tmp_path / "tsconfig.json"
        result = ts_unused_mod._run_tsc_unused_check(tmp_path, tsconfig)

        assert result.stdout == ""
        assert recorded["args"][:8] == [
            npx_path,
            "--no-install",
            "tsc",
            "--project",
            str(tsconfig),
            "--pretty",
            "false",
            "--noEmit",
        ]
        assert recorded["cwd"] == tmp_path
        assert recorded["timeout"] == 120

    def test_tsc_prefix_prefers_local_bin_over_npx(self, tmp_path, monkeypatch):
        """A project-local ``.bin/tsc`` wins over ``npx`` — npx must never
        be consulted first, or it can fetch an unpinned compiler."""
        bin_dir = tmp_path / "node_modules" / ".bin"
        bin_dir.mkdir(parents=True)
        (bin_dir / "tsc").touch()
        monkeypatch.setattr(
            ts_unused_mod, "resolve_tool_path", lambda *_a, **_k: "/opt/bin/npx"
        )
        assert ts_unused_mod._tsc_prefix(tmp_path) == [str(bin_dir / "tsc")]

    def test_tsc_prefix_npx_fallback_uses_no_install(self, tmp_path, monkeypatch):
        """Without a local ``.bin/tsc``, the npx fallback carries
        ``--no-install`` so npx never downloads an unpinned compiler."""
        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda name, *_a, **_k: "/opt/bin/npx" if name == "npx" else None,
        )
        assert ts_unused_mod._tsc_prefix(tmp_path) == [
            "/opt/bin/npx",
            "--no-install",
            "tsc",
        ]

    def test_tsc_prefix_ignores_local_bin_outside_allowed_root(
        self, tmp_path, monkeypatch
    ):
        """A compiler installed outside the allowed root is never selected."""
        project = tmp_path / "project"
        project.mkdir()
        bin_dir = tmp_path / "node_modules" / ".bin"
        bin_dir.mkdir(parents=True)
        (bin_dir / "tsc").touch()
        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda name, *_a, **_k: "/opt/bin/npx" if name == "npx" else None,
        )

        assert ts_unused_mod._tsc_prefix(project, allowed_root=project) == [
            "/opt/bin/npx",
            "--no-install",
            "tsc",
        ]
        assert ts_unused_mod._tsc_prefix(project, allowed_root=tmp_path) == [
            str(bin_dir / "tsc")
        ]

    def test_run_tsc_unused_check_threads_allowed_root_to_prefix(
        self, tmp_path, monkeypatch
    ):
        """The compiler runner honours the allowed root, not just project_root."""
        project = tmp_path / "project"
        project.mkdir()
        bin_dir = tmp_path / "node_modules" / ".bin"
        bin_dir.mkdir(parents=True)
        (bin_dir / "tsc").touch()
        recorded: list[list[str]] = []

        class _Result:
            returncode = 0
            stdout = ""
            stderr = ""

        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda name, *_a, **_k: "/opt/bin/npx" if name == "npx" else None,
        )
        monkeypatch.setattr(
            ts_unused_mod,
            "run_bounded",
            lambda argv, **kwargs: recorded.append(argv) or _Result(),
        )

        ts_unused_mod._run_tsc_unused_check(
            project, project / "tsconfig.json", allowed_root=project
        )
        assert recorded[0][0] == "/opt/bin/npx"

        recorded.clear()
        ts_unused_mod._run_tsc_unused_check(
            project, project / "tsconfig.json", allowed_root=tmp_path
        )
        assert recorded[0][0] == str(bin_dir / "tsc")

    def test_local_tsc_candidate_prefers_cmd_sibling_on_windows(
        self, tmp_path, monkeypatch
    ):
        """Windows local arm picks .bin/tsc.CMD over extensionless tsc.

        npm lays both beside each other; the extensionless file is
        not runnable by CreateProcess (WinError 193) and the spawn
        shim cannot wrap it, so the .CMD sibling must win. Off
        Windows the extensionless script stays first. Patch-context
        only — a leaked os.name patch flips pathlib's flavour.
        """
        from unittest.mock import patch

        bin_dir = tmp_path / "node_modules" / ".bin"
        bin_dir.mkdir(parents=True)
        (bin_dir / "tsc").touch()
        (bin_dir / "tsc.CMD").touch()
        with patch("amussis.languages.typescript.detectors.unused.os.name", "nt"):
            picked = ts_unused_mod._local_tsc_candidate(tmp_path)
        assert picked == bin_dir / "tsc.CMD"
        with patch("amussis.languages.typescript.detectors.unused.os.name", "posix"):
            picked = ts_unused_mod._local_tsc_candidate(tmp_path)
        assert picked == bin_dir / "tsc"

    def test_run_tsc_unused_check_passes_cmd_shim_as_direct_argv(
        self, tmp_path, monkeypatch
    ):
        """npx.CMD reaches the bounded runner as one direct argv element.

        The runner prepares the spawn internally (the cmd.exe shim
        string is pinned by the base exec-resolution tests), so the
        adapter seam must see the raw argv list — never a shell string
        and never ``shell=True`` — with the scanned project root as
        both cwd and the Windows kill resolution root.
        """

        class _Result:
            returncode = 0
            stdout = ""
            stderr = ""

        recorded: dict[str, object] = {}

        def _fake_run(*args, **kwargs):
            recorded["args"] = args[0]
            recorded["kwargs"] = kwargs
            return _Result()

        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda *_a, **_k: r"C:\Program Files\nodejs\npx.CMD",
        )
        monkeypatch.setattr(ts_unused_mod, "run_bounded", _fake_run)
        ts_unused_mod._run_tsc_unused_check(
            tmp_path, tmp_path / "tsconfig.json"
        )
        argv = recorded["args"]
        assert isinstance(argv, list)
        assert argv[0] == r"C:\Program Files\nodejs\npx.CMD"
        kwargs = recorded["kwargs"]
        assert kwargs["timeout"] == 120
        assert kwargs["cwd"] == tmp_path
        assert kwargs["scan_root"] == tmp_path
        assert kwargs.get("shell", False) is False

    def test_run_tsc_unused_check_cmd_shim_becomes_cmd_exe_string_at_spawn(
        self, tmp_path, monkeypatch
    ):
        """End to end through the real runner: npx.CMD argv → cmd.exe string.

        The runner's own ``prepare_spawn_command`` is forced to the base
        shim builder and ``Popen`` in the runner module is faked, pinning
        that the adapter hands the runner a direct argv list whose first
        element is the resolved .CMD path.
        """
        import amussis.base.process_runner as runner_mod
        from amussis.base.exec_resolution import shim_command_line

        captured: dict[str, object] = {}

        class _FakePopen:
            def __init__(self, cmd, **kwargs):
                captured["spawn"] = cmd
                self.returncode = 0
                self.stdout = None
                self.stderr = None
                self.stdin = None

            def communicate(self, input=None, timeout=None):
                return ("", "")

            def wait(self, timeout=None):
                return 0

        monkeypatch.setattr(
            runner_mod, "prepare_spawn_command", shim_command_line
        )
        monkeypatch.setattr(runner_mod.subprocess, "Popen", _FakePopen)
        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda *_a, **_k: r"C:\Program Files\nodejs\npx.CMD",
        )
        result = ts_unused_mod._run_tsc_unused_check(
            tmp_path, tmp_path / "tsconfig.json"
        )
        assert result.returncode == 0
        spawn = captured["spawn"]
        assert isinstance(spawn, str)
        assert spawn.startswith(f'{cmd_exe_path()} /d /s /c "')
        assert '"C:\\Program Files\\nodejs\\npx.CMD"' in spawn

    def test_run_tsc_unused_check_raises_without_npx(self, tmp_path, monkeypatch):
        monkeypatch.setattr(ts_unused_mod, "resolve_tool_path", lambda *_a, **_k: None)

        with pytest.raises(OSError, match="TypeScript compiler not found"):
            ts_unused_mod._run_tsc_unused_check(tmp_path, tmp_path / "tsconfig.json")

    def test_detect_unused_uses_deno_fallback_for_url_imports(
        self, tmp_path, monkeypatch
    ):
        """Deno-style URL imports should bypass tsc and use source-based fallback."""
        _write(
            tmp_path,
            "supabase/functions/edge.ts",
            (
                'import { serve } from "https://deno.land/std@0.177.0/http/server.ts";\n'
                "import { local } from './local.ts';\n"
                "const unusedVar = 1;\n"
                "local();\n"
            ),
        )
        _write(tmp_path, "supabase/functions/local.ts", "export function local() {}\n")

        def _should_not_run(*args, **kwargs):
            raise AssertionError("tsc subprocess should not run in Deno fallback mode")

        monkeypatch.setattr(ts_unused_mod, "run_bounded", _should_not_run)
        entries, total = detect_unused(tmp_path / "supabase/functions")
        names = {entry["name"] for entry in entries}
        assert "serve" in names
        assert "unusedVar" in names
        assert total == 2

    def test_detect_unused_fallback_category_filter(self, tmp_path, monkeypatch):
        """Deno fallback should honor --category filtering."""
        _write(
            tmp_path,
            "supabase/functions/main.ts",
            (
                "import { x } from './dep.ts';\n"
                "const unusedLocal = 1;\n"
                "console.log('hello')\n"
            ),
        )
        _write(tmp_path, "supabase/functions/dep.ts", "export const x = 1;\n")
        monkeypatch.setattr(
            ts_unused_mod,
            "run_bounded",
            lambda *args, **kwargs: (_ for _ in ()).throw(
                AssertionError("tsc subprocess should not run in Deno fallback mode")
            ),
        )

        imports_only, _ = detect_unused(tmp_path / "supabase/functions", "imports")
        vars_only, _ = detect_unused(tmp_path / "supabase/functions", "vars")
        assert all(entry["category"] == "imports" for entry in imports_only)
        assert all(entry["category"] == "vars" for entry in vars_only)
        assert any(entry["name"] == "x" for entry in imports_only)
        assert any(entry["name"] == "unusedLocal" for entry in vars_only)

    def test_detect_unused_non_deno_keeps_tsc_path(self, tmp_path, monkeypatch):
        """Regular TypeScript projects should still parse TS6133/TS6192 from tsc."""
        _write(tmp_path, "tsconfig.json", "{}\n")
        _write(tmp_path, "src/app.ts", "const x = 1;\n")
        _write(tmp_path, "tsconfig.json", "{}")

        class _Result:
            returncode = 1
            stdout = "src/app.ts(1,7): error TS6133: 'x' is declared but its value is never read.\n"
            stderr = ""

        calls = {"count": 0}

        def _fake_run(*args, **kwargs):
            calls["count"] += 1
            if "--showConfig" in args[0]:
                return subprocess.CompletedProcess(args[0], 0, "{}", "")
            return _Result()

        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda name, *_a, **_k: "/opt/homebrew/bin/npx" if name == "npx" else None,
        )
        monkeypatch.setattr(ts_unused_mod, "run_bounded", _fake_run)
        entries, total = detect_unused(tmp_path / "src")
        assert calls["count"] == 2
        assert total == 1
        assert entries and entries[0]["name"] == "x"

    def test_detect_unused_uses_nearest_project_tsconfig(self, tmp_path, monkeypatch):
        """A monorepo subproject scan should not compile the root project config."""
        api_path = tmp_path / "services" / "api"
        _write(tmp_path, "tsconfig.json", '{"files": []}\n')
        _write(api_path, "tsconfig.json", '{"include": ["src/**/*.ts"]}\n')
        _write(api_path, "src/app.ts", "const x = 1;\n")
        recorded: dict[str, object] = {}

        class _Result:
            returncode = 0
            stdout = ""
            stderr = ""

        def _fake_run(*args, **kwargs):
            argv = args[0]
            if "--showConfig" in argv:
                recorded["show_config_path"] = Path(argv[4])
                return subprocess.CompletedProcess(argv, 0, "{}", "")
            tsconfig_path = Path(argv[4])
            recorded["path"] = tsconfig_path
            recorded["config"] = json.loads(tsconfig_path.read_text())
            return _Result()

        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda name, *_a, **_k: "/opt/homebrew/bin/npx" if name == "npx" else None,
        )
        monkeypatch.setattr(ts_unused_mod, "run_bounded", _fake_run)

        detect_unused(api_path)

        assert recorded["show_config_path"] == api_path / "tsconfig.json"
        assert recorded["path"] == api_path / "tsconfig.json"
        assert recorded["config"] == {"include": ["src/**/*.ts"]}
        assert not (api_path / "tsconfig.amussis.json").exists()

    def test_detect_unused_root_deno_lock_does_not_force_fallback(
        self, tmp_path, monkeypatch
    ):
        """A repo-level deno.lock alone should not disable tsc-based unused detection."""
        _write(tmp_path, "deno.lock", "{}\n")
        _write(tmp_path, "tsconfig.json", "{}\n")
        _write(tmp_path, "src/app.ts", "const x = 1;\n")
        _write(tmp_path, "tsconfig.json", "{}")

        class _Result:
            returncode = 1
            stdout = "src/app.ts(1,7): error TS6133: 'x' is declared but its value is never read.\n"
            stderr = ""

        calls = {"count": 0}

        def _fake_run(*args, **kwargs):
            calls["count"] += 1
            if "--showConfig" in args[0]:
                return subprocess.CompletedProcess(args[0], 0, "{}", "")
            return _Result()

        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda name, *_a, **_k: "/opt/homebrew/bin/npx" if name == "npx" else None,
        )
        monkeypatch.setattr(ts_unused_mod, "run_bounded", _fake_run)
        entries, total = detect_unused(tmp_path / "src")
        assert calls["count"] == 2
        assert total == 1
        assert entries and entries[0]["name"] == "x"

    def test_detect_unused_uses_nearest_monorepo_tsconfig(self, tmp_path, monkeypatch):
        """A nested project must not inherit an unrelated root app config."""
        _write(tmp_path, "tsconfig.app.json", "{}\n")
        _write(tmp_path, "libs/contracts/tsconfig.json", "{}\n")
        _write(tmp_path, "libs/contracts/src/index.ts", "const x = 1;\n")

        recorded: dict[str, object] = {}

        class _Result:
            returncode = 0
            stdout = ""
            stderr = ""

        def _fake_run(project_root, tsconfig_path, **_kwargs):
            recorded["project_root"] = project_root
            recorded["tsconfig_path"] = tsconfig_path
            return _Result()

        monkeypatch.setattr(ts_unused_mod, "_show_config", lambda *_a, **_k: "{}")
        monkeypatch.setattr(ts_unused_mod, "_run_tsc_unused_check", _fake_run)

        entries, total = detect_unused(tmp_path / "libs/contracts")

        contracts = tmp_path / "libs" / "contracts"
        assert entries == []
        assert total == 1
        assert recorded["project_root"] == contracts
        assert recorded["tsconfig_path"] == contracts / "tsconfig.json"
        assert not (contracts / "tsconfig.amussis.json").exists()


class TestReadOnlyScanSafety:
    """Unused checks never create, overwrite or delete files in the scan tree."""

    def test_detect_unused_leaves_scan_tree_unchanged_with_sentinel(
        self, tmp_path, monkeypatch
    ):
        """A pre-existing tsconfig.amussis.json is untouched and no temp files appear."""
        project = tmp_path.resolve()
        _write(project, "tsconfig.json", '{"include": ["src/**/*"]}\n')
        _write(project, "src/app.ts", "const unused = 1;\n")
        sentinel = _write(
            project, "tsconfig.amussis.json", '{"sentinel": true}\n'
        )
        sentinel_bytes = sentinel.read_bytes()
        before = _tree_snapshot(project)
        compiled: list[Path] = []

        def _fake_run(*args, **kwargs):
            argv = args[0]
            if "--showConfig" in argv:
                return subprocess.CompletedProcess(
                    argv,
                    0,
                    json.dumps({"files": ["src/app.ts"], "references": []}),
                    "",
                )
            compiled.append(Path(argv[4]))
            return subprocess.CompletedProcess(
                argv,
                1,
                "src/app.ts(1,7): error TS6133: 'unused' is declared but its value is never read.\n",
                "",
            )

        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda name, *_a, **_k: "/opt/bin/npx" if name == "npx" else None,
        )
        monkeypatch.setattr(ts_unused_mod, "run_bounded", _fake_run)

        entries, total = detect_unused(project)

        assert [entry["name"] for entry in entries] == ["unused"]
        assert total == 1
        assert compiled == [project / "tsconfig.json"]
        assert sentinel.read_bytes() == sentinel_bytes
        assert _tree_snapshot(project) == before

    def test_reference_config_uses_external_anchored_wrapper(
        self, tmp_path, monkeypatch
    ):
        """Reference-bearing configs get a unique external wrapper anchored to the config dir."""
        project = tmp_path.resolve()
        _write(
            project,
            "tsconfig.json",
            json.dumps(
                {
                    "include": ["src/**/*"],
                    "references": [{"path": "./tsconfig.lib.json"}],
                }
            ),
        )
        _write(project, "tsconfig.lib.json", '{"include": ["src/**/*"]}\n')
        _write(project, "src/app.ts", "const unused = 1;\n")
        (project / "node_modules" / "@types").mkdir(parents=True)
        before = _tree_snapshot(project)
        show_calls: list[Path] = []
        compiled: list[dict[str, object]] = []

        def _fake_run(*args, **kwargs):
            argv = args[0]
            config_arg = Path(argv[4])
            if "--showConfig" in argv:
                show_calls.append(config_arg)
                if config_arg.name == "tsconfig.json":
                    return subprocess.CompletedProcess(
                        argv,
                        0,
                        json.dumps(
                            {
                                "files": ["src/app.ts"],
                                "references": [{"path": "./tsconfig.lib.json"}],
                                "compilerOptions": {},
                            }
                        ),
                        "",
                    )
                return subprocess.CompletedProcess(
                    argv,
                    0,
                    json.dumps({"files": ["src/app.ts"], "references": []}),
                    "",
                )
            if config_arg.name == "tsconfig.amussis.json":
                payload = json.loads(config_arg.read_text(encoding="utf-8"))
                compiled.append(
                    {
                        "path": config_arg,
                        "payload": payload,
                        "wrapper_existed": config_arg.exists(),
                    }
                )
                return subprocess.CompletedProcess(
                    argv,
                    1,
                    "src/app.ts(1,7): error TS6133: 'unused' is declared but its value is never read.\n",
                    "",
                )
            compiled.append({"path": config_arg, "payload": None})
            return subprocess.CompletedProcess(argv, 0, "", "")

        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda name, *_a, **_k: "/opt/bin/npx" if name == "npx" else None,
        )
        monkeypatch.setattr(ts_unused_mod, "run_bounded", _fake_run)

        entries, _ = detect_unused(project)

        assert [entry["name"] for entry in entries] == ["unused"]
        wrapper_calls = [
            call for call in compiled if call["payload"] is not None
        ]
        assert len(wrapper_calls) == 1
        wrapper_path = wrapper_calls[0]["path"]
        payload = wrapper_calls[0]["payload"]
        assert wrapper_calls[0]["wrapper_existed"] is True
        assert isinstance(wrapper_path, Path)
        assert not wrapper_path.resolve().is_relative_to(project)
        assert not wrapper_path.exists()
        assert not wrapper_path.parent.exists()
        assert payload["extends"] == str(project / "tsconfig.json")
        assert payload["files"] == [str((project / "src/app.ts").resolve())]
        assert payload["include"] == []
        assert payload["exclude"] == []
        compiler_options = payload["compilerOptions"]
        assert compiler_options["noUnusedLocals"] is True
        assert compiler_options["noUnusedParameters"] is True
        assert "rootDir" not in compiler_options
        assert str((project / "node_modules" / "@types").resolve()) in (
            compiler_options["typeRoots"]
        )
        assert (project / "tsconfig.json") in show_calls
        assert (project / "tsconfig.lib.json") in show_calls
        assert _tree_snapshot(project) == before

    @pytest.mark.parametrize(
        "shown",
        [
            "",
            "not json",
            "[]",
            "null",
            '{"references": "bad"}',
            '{"references": [null, 1, {"path": 2}]}',
        ],
    )
    def test_malformed_show_config_runs_the_original_project(
        self, tmp_path, monkeypatch, shown
    ):
        """Without a usable effective config, tsc's own program is the authority."""
        project = tmp_path.resolve()
        _write(project, "tsconfig.json", "{}\n")
        _write(project, "src/app.ts", "const unused = 1;\n")
        before = _tree_snapshot(project)
        compiled: list[Path] = []

        def _fake_run(*args, **kwargs):
            argv = args[0]
            if "--showConfig" in argv:
                return subprocess.CompletedProcess(argv, 0, shown, "")
            compiled.append(Path(argv[4]))
            return subprocess.CompletedProcess(
                argv,
                1,
                "src/app.ts(1,7): error TS6133: 'unused' is declared but its value is never read.\n",
                "",
            )

        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda name, *_a, **_k: "/opt/bin/npx" if name == "npx" else None,
        )
        monkeypatch.setattr(ts_unused_mod, "run_bounded", _fake_run)

        entries, _ = detect_unused(project)

        assert [entry["name"] for entry in entries] == ["unused"]
        assert compiled == [project / "tsconfig.json"]
        assert _tree_snapshot(project) == before

    def test_solution_style_root_runs_the_original_project(
        self, tmp_path, monkeypatch
    ):
        """A files: [] root has no program of its own; no file set is synthesized."""
        project = tmp_path.resolve()
        _write(
            project,
            "tsconfig.json",
            json.dumps(
                {"files": [], "references": [{"path": "./tsconfig.lib.json"}]}
            ),
        )
        _write(project, "tsconfig.lib.json", "{}\n")
        _write(project, "src/app.ts", "const unused = 1;\n")
        before = _tree_snapshot(project)
        compiled: list[Path] = []

        def _fake_run(*args, **kwargs):
            argv = args[0]
            config_arg = Path(argv[4])
            if "--showConfig" in argv:
                payload: dict[str, object] = {"compilerOptions": {}}
                if config_arg.name == "tsconfig.json":
                    payload["references"] = [{"path": "./tsconfig.lib.json"}]
                return subprocess.CompletedProcess(
                    argv, 0, json.dumps(payload), ""
                )
            compiled.append(config_arg)
            return subprocess.CompletedProcess(argv, 0, "", "")

        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda name, *_a, **_k: "/opt/bin/npx" if name == "npx" else None,
        )
        monkeypatch.setattr(ts_unused_mod, "run_bounded", _fake_run)

        entries, _ = detect_unused(project)

        assert entries == []
        assert compiled == [
            project / "tsconfig.json",
            project / "tsconfig.lib.json",
        ]
        assert _tree_snapshot(project) == before

    def test_unresolved_extends_chain_refuses_the_wrapper(
        self, tmp_path, monkeypatch
    ):
        """An exports-mapped package target cannot be proven; refuse to wrap."""
        project = tmp_path.resolve()
        _write(
            project,
            "tsconfig.json",
            json.dumps(
                {
                    "extends": "my-base",
                    "references": [{"path": "./tsconfig.lib.json"}],
                }
            ),
        )
        _write(project, "tsconfig.lib.json", "{}\n")
        _write(
            project,
            "node_modules/my-base/package.json",
            json.dumps(
                {"name": "my-base", "exports": {".": "./configs/base.json"}}
            ),
        )
        _write(
            project,
            "node_modules/my-base/configs/base.json",
            json.dumps({"compilerOptions": {"strict": True}}),
        )
        _write(project, "src/app.ts", "const unused = 1;\n")
        before = _tree_snapshot(project)
        compile_calls: list = []

        def _fake_run(*args, **kwargs):
            argv = args[0]
            if "--showConfig" in argv:
                return subprocess.CompletedProcess(
                    argv,
                    0,
                    json.dumps(
                        {
                            "files": ["src/app.ts"],
                            "references": [{"path": "./tsconfig.lib.json"}],
                            "compilerOptions": {},
                        }
                    ),
                    "",
                )
            compile_calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, "", "")

        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda name, *_a, **_k: "/opt/bin/npx" if name == "npx" else None,
        )
        monkeypatch.setattr(ts_unused_mod, "run_bounded", _fake_run)

        with pytest.raises(CommandError, match="extends chain could not be resolved"):
            detect_unused(project)

        assert compile_calls == []
        assert _tree_snapshot(project) == before

    def test_suffix_extends_configdir_is_refused(self, tmp_path, monkeypatch):
        """`./tsconfig.base` resolves to tsconfig.base.json; its ${configDir} counts."""
        project = tmp_path.resolve()
        _write(
            project,
            "tsconfig.base.json",
            json.dumps(
                {"compilerOptions": {"baseUrl": "${configDir}/src"}}
            ),
        )
        _write(
            project,
            "tsconfig.json",
            json.dumps(
                {
                    "extends": "./tsconfig.base",
                    "references": [{"path": "./tsconfig.lib.json"}],
                }
            ),
        )
        _write(project, "tsconfig.lib.json", "{}\n")
        _write(project, "src/app.ts", "const unused = 1;\n")
        before = _tree_snapshot(project)
        compile_calls: list = []

        def _fake_run(*args, **kwargs):
            argv = args[0]
            if "--showConfig" in argv:
                return subprocess.CompletedProcess(
                    argv,
                    0,
                    json.dumps(
                        {
                            "files": ["src/app.ts"],
                            "references": [{"path": "./tsconfig.lib.json"}],
                            "compilerOptions": {},
                        }
                    ),
                    "",
                )
            compile_calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, "", "")

        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda name, *_a, **_k: "/opt/bin/npx" if name == "npx" else None,
        )
        monkeypatch.setattr(ts_unused_mod, "run_bounded", _fake_run)

        with pytest.raises(CommandError, match="configDir"):
            detect_unused(project)

        assert compile_calls == []
        assert _tree_snapshot(project) == before

    def test_package_extends_configdir_is_refused(self, tmp_path, monkeypatch):
        """A bare-package base is reached through node_modules; its ${configDir} counts."""
        project = tmp_path.resolve()
        _write(
            project,
            "node_modules/my-base/package.json",
            json.dumps({"name": "my-base"}),
        )
        _write(
            project,
            "node_modules/my-base/tsconfig.json",
            json.dumps(
                {"compilerOptions": {"baseUrl": "${configDir}/src"}}
            ),
        )
        _write(
            project,
            "tsconfig.json",
            json.dumps(
                {
                    "extends": "my-base",
                    "references": [{"path": "./tsconfig.lib.json"}],
                }
            ),
        )
        _write(project, "tsconfig.lib.json", "{}\n")
        _write(project, "src/app.ts", "const unused = 1;\n")
        before = _tree_snapshot(project)
        compile_calls: list = []

        def _fake_run(*args, **kwargs):
            argv = args[0]
            if "--showConfig" in argv:
                return subprocess.CompletedProcess(
                    argv,
                    0,
                    json.dumps(
                        {
                            "files": ["src/app.ts"],
                            "references": [{"path": "./tsconfig.lib.json"}],
                            "compilerOptions": {},
                        }
                    ),
                    "",
                )
            compile_calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, "", "")

        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda name, *_a, **_k: "/opt/bin/npx" if name == "npx" else None,
        )
        monkeypatch.setattr(ts_unused_mod, "run_bounded", _fake_run)

        with pytest.raises(CommandError, match="configDir"):
            detect_unused(project)

        assert compile_calls == []
        assert _tree_snapshot(project) == before

    def test_wrapper_anchors_empty_type_roots_without_project_types(
        self, tmp_path, monkeypatch
    ):
        """Without ancestor @types, wrapper pins an empty anchored typeRoots."""
        project = tmp_path.resolve()
        _write(
            project,
            "tsconfig.json",
            json.dumps({"references": [{"path": "./tsconfig.lib.json"}]}),
        )
        _write(project, "tsconfig.lib.json", "{}\n")
        _write(project, "src/app.ts", "const unused = 1;\n")
        wrappers: list[dict] = []

        def _fake_run(*args, **kwargs):
            argv = args[0]
            config_arg = Path(argv[4])
            if "--showConfig" in argv:
                if config_arg.name == "tsconfig.json":
                    return subprocess.CompletedProcess(
                        argv,
                        0,
                        json.dumps(
                            {
                                "files": ["src/app.ts"],
                                "references": [
                                    {"path": "./tsconfig.lib.json"}
                                ],
                            }
                        ),
                        "",
                    )
                return subprocess.CompletedProcess(
                    argv,
                    0,
                    json.dumps({"files": [], "references": []}),
                    "",
                )
            if config_arg.name == "tsconfig.amussis.json":
                wrappers.append(
                    json.loads(config_arg.read_text(encoding="utf-8"))
                )
            return subprocess.CompletedProcess(argv, 0, "", "")

        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda name, *_a, **_k: "/opt/bin/npx" if name == "npx" else None,
        )
        monkeypatch.setattr(ts_unused_mod, "run_bounded", _fake_run)

        detect_unused(project)

        assert len(wrappers) == 1
        assert wrappers[0]["compilerOptions"]["typeRoots"] == []

    def test_detect_unused_follows_project_references_without_tree_writes(
        self, tmp_path, monkeypatch
    ):
        """Reference traversal still finds TS6133 in a referenced config."""
        project = tmp_path.resolve()
        _write(
            project,
            "tsconfig.json",
            json.dumps(
                {
                    "files": ["src/root.ts"],
                    "references": [{"path": "./tsconfig.lib.json"}],
                }
            ),
        )
        _write(project, "tsconfig.lib.json", '{"include": ["src/**/*"]}\n')
        _write(project, "src/root.ts", "export const root = 1;\n")
        _write(project, "src/app.ts", "const unused = 1;\n")
        before = _tree_snapshot(project)
        show_calls: list[Path] = []
        compiled: list[Path] = []

        def _fake_run(*args, **kwargs):
            argv = args[0]
            config_arg = Path(argv[4])
            if "--showConfig" in argv:
                show_calls.append(config_arg)
                if config_arg.name == "tsconfig.json":
                    return subprocess.CompletedProcess(
                        argv,
                        0,
                        json.dumps(
                            {
                                "files": ["src/root.ts"],
                                "references": [
                                    {"path": "./tsconfig.lib.json"}
                                ],
                                "compilerOptions": {},
                            }
                        ),
                        "",
                    )
                return subprocess.CompletedProcess(
                    argv,
                    0,
                    json.dumps(
                        {
                            "files": ["src/app.ts"],
                            "references": [],
                            "compilerOptions": {},
                        }
                    ),
                    "",
                )
            compiled.append(config_arg)
            if config_arg.name == "tsconfig.lib.json":
                return subprocess.CompletedProcess(
                    argv,
                    1,
                    "src/app.ts(1,7): error TS6133: 'unused' is declared but its value is never read.\n",
                    "",
                )
            return subprocess.CompletedProcess(argv, 0, "", "")

        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda name, *_a, **_k: "/opt/bin/npx" if name == "npx" else None,
        )
        monkeypatch.setattr(ts_unused_mod, "run_bounded", _fake_run)

        entries, total = detect_unused(project)

        assert total == 2
        assert [entry["name"] for entry in entries] == ["unused"]
        assert (project / "tsconfig.json") in show_calls
        assert (project / "tsconfig.lib.json") in show_calls
        assert (project / "tsconfig.lib.json") in compiled
        wrapper_calls = [
            path for path in compiled if path.name == "tsconfig.amussis.json"
        ]
        assert len(wrapper_calls) == 1
        assert not wrapper_calls[0].resolve().is_relative_to(project)
        assert not wrapper_calls[0].exists()
        assert _tree_snapshot(project) == before

    def test_detect_unused_refuses_reference_outside_scan_root(
        self, tmp_path, monkeypatch
    ):
        """A reference escaping the scan root never executes the external project."""
        project = tmp_path.resolve() / "project"
        outside = tmp_path.resolve() / "outside"
        _write(
            project,
            "tsconfig.json",
            json.dumps(
                {
                    "files": ["src/app.ts"],
                    "references": [{"path": "../outside/tsconfig.lib.json"}],
                }
            ),
        )
        _write(outside, "tsconfig.lib.json", "{}\n")
        _write(project, "src/app.ts", "const unused = 1;\n")
        before = _tree_snapshot(project)
        calls: list[list[str]] = []

        def _fake_run(*args, **kwargs):
            argv = args[0]
            calls.append(argv)
            if "--showConfig" in argv:
                return subprocess.CompletedProcess(
                    argv,
                    0,
                    json.dumps(
                        {
                            "files": ["src/app.ts"],
                            "references": [
                                {"path": "../outside/tsconfig.lib.json"}
                            ],
                            "compilerOptions": {},
                        }
                    ),
                    "",
                )
            return subprocess.CompletedProcess(argv, 0, "", "")

        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda name, *_a, **_k: "/opt/bin/npx" if name == "npx" else None,
        )
        monkeypatch.setattr(ts_unused_mod, "run_bounded", _fake_run)

        with pytest.raises(CommandError) as excinfo:
            detect_unused(project)

        assert str((outside / "tsconfig.lib.json").resolve()) in excinfo.value.message
        assert str(project) in excinfo.value.message
        assert [argv for argv in calls if "--showConfig" not in argv] == []
        assert _tree_snapshot(project) == before

    @pytest.mark.skipif(os.name == "nt", reason="POSIX symlink loop")
    def test_detect_unused_refuses_unresolvable_reference(
        self, tmp_path, monkeypatch
    ):
        """A reference whose real path cannot be resolved is refused, not followed."""
        project = tmp_path.resolve() / "project"
        loop = project / "loop"
        loop.mkdir(parents=True)
        try:
            (loop / "a").symlink_to(loop / "b")
            (loop / "b").symlink_to(loop / "a")
        except OSError:
            pytest.skip("symlinks unavailable")
        _write(project, "tsconfig.json", json.dumps({"files": ["src/app.ts"]}))
        _write(project, "src/app.ts", "const unused = 1;\n")
        calls: list[list[str]] = []

        def _fake_run(*args, **kwargs):
            argv = args[0]
            calls.append(argv)
            if "--showConfig" in argv:
                return subprocess.CompletedProcess(
                    argv,
                    0,
                    json.dumps(
                        {
                            "files": ["src/app.ts"],
                            "references": [{"path": "./loop/a/tsconfig.json"}],
                            "compilerOptions": {},
                        }
                    ),
                    "",
                )
            return subprocess.CompletedProcess(argv, 0, "", "")

        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda name, *_a, **_k: "/opt/bin/npx" if name == "npx" else None,
        )
        monkeypatch.setattr(ts_unused_mod, "run_bounded", _fake_run)

        with pytest.raises(
            CommandError, match="Cannot resolve TypeScript project reference"
        ):
            detect_unused(project)

        assert [argv for argv in calls if "--showConfig" not in argv] == []

    @pytest.mark.skipif(os.name == "nt", reason="POSIX symlink")
    def test_extract_references_refuses_symlinked_config_outside_root(
        self, tmp_path
    ):
        """A config symlink under an in-root directory cannot escape the root."""
        from amussis.languages.typescript.detectors.unused_config import (
            extract_references,
        )

        project = tmp_path.resolve() / "project"
        outside = tmp_path.resolve() / "outside"
        (project / "lib").mkdir(parents=True)
        outside.mkdir()
        (outside / "tsconfig.json").write_text("{}\n", encoding="utf-8")
        try:
            (project / "lib" / "tsconfig.json").symlink_to(
                outside / "tsconfig.json"
            )
        except OSError:
            pytest.skip("symlinks unavailable")

        with pytest.raises(
            CommandError,
            match="Refusing to follow TypeScript project reference outside",
        ):
            extract_references(
                project / "tsconfig.json",
                {"references": [{"path": "./lib"}]},
                allowed_root=project,
            )

    @pytest.mark.parametrize("source", ["env", "tempdir"])
    def test_detect_unused_refuses_temp_base_inside_scan_tree(
        self, tmp_path, monkeypatch, source
    ):
        """A temporary directory inside the scanned tree is refused before any spawn."""
        project = tmp_path.resolve()
        _write(
            project,
            "tsconfig.json",
            json.dumps({"references": [{"path": "./tsconfig.lib.json"}]}),
        )
        _write(project, "src/app.ts", "const unused = 1;\n")
        inside = project / "tmp-inside"
        inside.mkdir()
        if source == "env":
            monkeypatch.setattr(tempfile, "tempdir", None)
            monkeypatch.setenv("TMPDIR", str(inside))
        else:
            monkeypatch.setattr(tempfile, "tempdir", str(inside))
        before = _tree_snapshot(project)
        calls: list = []

        def _fake_run(*args, **kwargs):
            calls.append(args[0])
            return subprocess.CompletedProcess(args[0], 0, "{}", "")

        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda name, *_a, **_k: "/opt/bin/npx" if name == "npx" else None,
        )
        monkeypatch.setattr(ts_unused_mod, "run_bounded", _fake_run)

        with pytest.raises(CommandError, match="inside the scanned project tree"):
            detect_unused(project)

        assert calls == []
        assert list(inside.iterdir()) == []
        assert _tree_snapshot(project) == before

    def test_detect_unused_rejects_configdir_chain_without_temp_write(
        self, tmp_path, monkeypatch
    ):
        """Inherited ${configDir} semantics cannot survive a temp wrapper; refuse."""
        project = tmp_path.resolve()
        _write(
            project,
            "tsconfig.base.json",
            json.dumps(
                {"compilerOptions": {"baseUrl": "${configDir}/src"}}
            ),
        )
        _write(
            project,
            "tsconfig.json",
            json.dumps(
                {
                    "extends": "./tsconfig.base.json",
                    "references": [{"path": "./tsconfig.lib.json"}],
                }
            ),
        )
        _write(project, "tsconfig.lib.json", "{}\n")
        _write(project, "src/app.ts", "const unused = 1;\n")
        before = _tree_snapshot(project)
        compile_calls: list = []

        def _fake_run(*args, **kwargs):
            argv = args[0]
            if "--showConfig" in argv:
                return subprocess.CompletedProcess(
                    argv,
                    0,
                    json.dumps(
                        {
                            "files": ["src/app.ts"],
                            "references": [{"path": "./tsconfig.lib.json"}],
                            "compilerOptions": {},
                        }
                    ),
                    "",
                )
            compile_calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, "", "")

        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda name, *_a, **_k: "/opt/bin/npx" if name == "npx" else None,
        )
        monkeypatch.setattr(ts_unused_mod, "run_bounded", _fake_run)

        with pytest.raises(CommandError, match="configDir"):
            detect_unused(project)

        assert compile_calls == []
        assert _tree_snapshot(project) == before

    @pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
    def test_detect_unused_succeeds_in_read_only_checkout(
        self, tmp_path, monkeypatch
    ):
        """A read-only checkout must not fail because detection needs temp space."""
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            pytest.skip("root ignores read-only permissions")
        project = tmp_path.resolve()
        _write(
            project,
            "tsconfig.json",
            json.dumps({"references": [{"path": "./tsconfig.lib.json"}]}),
        )
        _write(project, "tsconfig.lib.json", "{}\n")
        _write(project, "src/app.ts", "const unused = 1;\n")
        compiled: list[Path] = []

        def _fake_run(*args, **kwargs):
            argv = args[0]
            config_arg = Path(argv[4])
            if "--showConfig" in argv:
                if config_arg.name == "tsconfig.json":
                    return subprocess.CompletedProcess(
                        argv,
                        0,
                        json.dumps(
                            {
                                "files": ["src/app.ts"],
                                "references": [
                                    {"path": "./tsconfig.lib.json"}
                                ],
                                "compilerOptions": {},
                            }
                        ),
                        "",
                    )
                return subprocess.CompletedProcess(
                    argv,
                    0,
                    json.dumps({"files": [], "references": []}),
                    "",
                )
            compiled.append(config_arg)
            if config_arg.name == "tsconfig.amussis.json":
                return subprocess.CompletedProcess(
                    argv,
                    1,
                    "src/app.ts(1,7): error TS6133: 'unused' is declared but its value is never read.\n",
                    "",
                )
            return subprocess.CompletedProcess(argv, 0, "", "")

        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda name, *_a, **_k: "/opt/bin/npx" if name == "npx" else None,
        )
        monkeypatch.setattr(ts_unused_mod, "run_bounded", _fake_run)

        permissions: list[tuple[Path, int]] = []
        entries = sorted(
            project.rglob("*"),
            key=lambda path: len(path.parts),
            reverse=True,
        )
        for path in entries:
            permissions.append((path, stat.S_IMODE(path.stat().st_mode)))
        permissions.append(
            (project, stat.S_IMODE(project.stat().st_mode))
        )
        try:
            for path, _ in permissions:
                path.chmod(0o555 if path.is_dir() else 0o444)
            found, _ = detect_unused(project)
        finally:
            for path, mode in permissions:
                path.chmod(mode)

        assert [entry["name"] for entry in found] == ["unused"]
        wrappers = [
            path for path in compiled if path.name == "tsconfig.amussis.json"
        ]
        assert len(wrappers) == 1
        assert not wrappers[0].resolve().is_relative_to(project)
        assert not wrappers[0].exists()
        assert not wrappers[0].parent.exists()

    def test_concurrent_reference_scans_use_unique_external_wrappers(
        self, tmp_path, monkeypatch
    ):
        """Concurrent scans get distinct temp dirs outside the tree and clean up."""
        monkeypatch.setenv("AMUSSIS_ROOT", str(tmp_path))
        projects: list[Path] = []
        for name in ("one", "two"):
            project = tmp_path.resolve() / name
            _write(
                project,
                "tsconfig.json",
                json.dumps({"references": [{"path": "./lib/tsconfig.lib.json"}]}),
            )
            _write(
                project,
                "lib/tsconfig.lib.json",
                '{"include": ["../src/**/*"]}\n',
            )
            _write(project, "src/app.ts", "const unused = 1;\n")
            projects.append(project)
        barrier = threading.Barrier(2)
        lock = threading.Lock()
        wrappers: list[tuple[Path, dict]] = []

        def _fake_show_config(project_root, tsconfig_path, **_kwargs):
            if tsconfig_path.name == "tsconfig.json":
                return json.dumps(
                    {
                        "files": ["src/app.ts"],
                        "references": [{"path": "./lib/tsconfig.lib.json"}],
                    }
                )
            return json.dumps({"files": [], "references": []})

        def _fake_check(project_root, tsconfig_path, **_kwargs):
            if tsconfig_path.name == "tsconfig.amussis.json":
                payload = json.loads(tsconfig_path.read_text(encoding="utf-8"))
                with lock:
                    wrappers.append((tsconfig_path, payload))
                barrier.wait(timeout=10)
            return subprocess.CompletedProcess([], 0, "", "")

        monkeypatch.setattr(ts_unused_mod, "_show_config", _fake_show_config)
        monkeypatch.setattr(ts_unused_mod, "_run_tsc_unused_check", _fake_check)
        errors: list[BaseException] = []

        def _run(project: Path) -> None:
            try:
                detect_unused(project)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)
                try:
                    barrier.abort()
                except Exception:
                    pass

        threads = [
            threading.Thread(target=_run, args=(project,))
            for project in projects
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=15)

        assert not any(thread.is_alive() for thread in threads)
        assert errors == []
        assert len(wrappers) == 2
        assert wrappers[0][0] != wrappers[1][0]
        assert wrappers[0][0].parent != wrappers[1][0].parent
        for wrapper_path, payload in wrappers:
            assert wrapper_path.name == "tsconfig.amussis.json"
            assert not wrapper_path.resolve().is_relative_to(tmp_path.resolve())
            assert Path(payload["extends"]).name == "tsconfig.json"
            assert not wrapper_path.exists()
            assert not wrapper_path.parent.exists()


class TestCompilerInvocationFailure:
    """`npx --no-install tsc` failing to run the compiler is not a clean zero."""

    def _npx_failure_run(self):
        class _Result:
            returncode = 1
            stdout = ""
            stderr = (
                "npm error could not determine executable to run\n"
                "npm error command failed\n"
            )

        def _fake_run(*args, **kwargs):
            if "--showConfig" in args[0]:
                return subprocess.CompletedProcess(args[0], 0, "{}", "")
            return _Result()

        return _fake_run

    def test_show_config_degrades_when_batch_shim_invocation_is_refused(
        self, tmp_path, monkeypatch
    ):
        """Best-effort --showConfig treats an unsafe shim argv as no config."""
        from amussis.base.exec_resolution import UnsafeToolInvocationError

        monkeypatch.setattr(
            ts_unused_mod, "resolve_tool_path", lambda *_a, **_k: "/opt/bin/npx"
        )

        def _refuse(*args, **kwargs):
            raise UnsafeToolInvocationError(
                "batch shim invocation refused: argv[1] contains '&'"
            )

        monkeypatch.setattr(ts_unused_mod, "run_bounded", _refuse)
        assert (
            ts_unused_mod._show_config(tmp_path, tmp_path / "tsconfig.json")
            is None
        )

    def test_unsafe_shim_invocation_raises_command_error(
        self, tmp_path, monkeypatch
    ):
        """The compiler spawn maps an unsafe shim argv to CommandError."""
        from amussis.base.exec_resolution import UnsafeToolInvocationError

        _write(tmp_path, "tsconfig.json", "{}\n")
        _write(tmp_path, "src/app.ts", "const x = 1;\n")
        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda name, *_a, **_k: "/opt/bin/npx" if name == "npx" else None,
        )

        def _refuse(*args, **kwargs):
            raise UnsafeToolInvocationError(
                "batch shim invocation refused: argv[1] contains '&'"
            )

        monkeypatch.setattr(ts_unused_mod, "run_bounded", _refuse)
        with pytest.raises(CommandError) as excinfo:
            detect_unused(tmp_path / "src")
        assert "batch shim invocation refused" in excinfo.value.message

    def test_npx_no_install_failure_is_not_a_clean_zero_result(
        self, tmp_path, monkeypatch
    ):
        """npm error lines match no TS diagnostic; they must not filter to zero.

        Fail-pre: the npm lines matched neither the TS6133/TS6192 regexes nor
        the ``error TS`` config prefix, ``detect_unused`` returned ``([], N)``
        and no reduced-coverage record was made — the scan reported zero
        unused findings for a tree the compiler never read, contradicting
        docs/reference/trust.md ("a missing tool is reported unavailable").
        """
        _write(tmp_path, "tsconfig.json", "{}\n")
        _write(tmp_path, "src/app.ts", "const x = 1;\n")
        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda name, *_a, **_k: "/opt/bin/npx" if name == "npx" else None,
        )
        monkeypatch.setattr(ts_unused_mod, "run_bounded", self._npx_failure_run())

        with pytest.raises(CommandError) as excinfo:
            detect_unused(tmp_path / "src")
        assert "npm error" in excinfo.value.message

    def test_phase_unused_raises_like_the_missing_compiler_path(
        self, tmp_path, monkeypatch
    ):
        """Same channel as a missing compiler: raise, so phase isolation records it.

        The missing-tool path (no local tsc, no npx, no tsc) raises
        ``CommandError`` from ``detect_unused``; the scan's isolation boundary
        turns that raise into the reduced-coverage record. An
        ``npx --no-install`` invocation failure must land in that same
        channel, not in a silent ``([], total)`` return.
        """
        from amussis.languages.framework import make_lang_run
        from amussis.languages.typescript import TypeScriptConfig
        from amussis.languages.typescript.phases_basic import phase_unused

        _write(tmp_path, "tsconfig.json", "{}\n")
        _write(tmp_path, "src/app.ts", "const x = 1;\n")
        lang = make_lang_run(TypeScriptConfig())

        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda name, *_a, **_k: "/opt/bin/npx" if name == "npx" else None,
        )
        monkeypatch.setattr(ts_unused_mod, "run_bounded", self._npx_failure_run())
        with pytest.raises(CommandError):
            phase_unused(tmp_path / "src", lang)

        monkeypatch.setattr(ts_unused_mod, "resolve_tool_path", lambda *_a, **_k: None)
        with pytest.raises(CommandError):
            phase_unused(tmp_path / "src", lang)

    def test_nonzero_returncode_without_npm_markers_is_not_a_clean_zero(
        self, tmp_path, monkeypatch
    ):
        """The returncode arm fails independently of the npm-marker arm.

        The invocation-failure channel has two arms — npm invocation-error
        lines, and a nonzero returncode without located diagnostics. The
        other cases combine both signals, so this one uses silent nonzero
        output to pin the returncode arm on its own.
        """

        class _Result:
            returncode = 1
            stdout = ""
            stderr = ""

        def _fake_run(*args, **kwargs):
            if "--showConfig" in args[0]:
                return subprocess.CompletedProcess(args[0], 0, "{}", "")
            return _Result()

        _write(tmp_path, "tsconfig.json", "{}\n")
        _write(tmp_path, "src/app.ts", "const x = 1;\n")
        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda name, *_a, **_k: "/opt/bin/npx" if name == "npx" else None,
        )
        monkeypatch.setattr(ts_unused_mod, "run_bounded", _fake_run)

        with pytest.raises(CommandError):
            detect_unused(tmp_path / "src")

    def test_npx_failure_without_a_returncode_is_not_a_clean_zero(
        self, tmp_path, monkeypatch
    ):
        """The npm wrapper's own error lines are the failure signal, rc or not.

        A result object with no usable ``returncode`` attribute at all must
        still not filter to zero findings: ``npx`` reporting it could not
        determine the executable is recognisable from the output itself.
        """
        _write(tmp_path, "tsconfig.json", "{}\n")
        _write(tmp_path, "src/app.ts", "const x = 1;\n")

        class _Result:
            stdout = ""
            stderr = "npm error could not determine executable to run\n"

        def _fake_run(*args, **kwargs):
            if "--showConfig" in args[0]:
                return subprocess.CompletedProcess(args[0], 0, "{}", "")
            return _Result()

        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda name, *_a, **_k: "/opt/bin/npx" if name == "npx" else None,
        )
        monkeypatch.setattr(ts_unused_mod, "run_bounded", _fake_run)

        with pytest.raises(CommandError):
            detect_unused(tmp_path / "src")

    def test_clean_empty_tsc_run_remains_a_clean_zero(self, tmp_path, monkeypatch):
        """Exit 0 with no output is a measured clean tree, not a failure."""
        _write(tmp_path, "tsconfig.json", "{}\n")
        _write(tmp_path, "src/app.ts", "export const x = 1;\n")

        class _Result:
            returncode = 0
            stdout = ""
            stderr = ""

        def _fake_run(*args, **kwargs):
            if "--showConfig" in args[0]:
                return subprocess.CompletedProcess(args[0], 0, "{}", "")
            return _Result()

        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda name, *_a, **_k: "/opt/bin/npx" if name == "npx" else None,
        )
        monkeypatch.setattr(ts_unused_mod, "run_bounded", _fake_run)

        entries, total = detect_unused(tmp_path / "src")
        assert entries == []
        assert total == 1

    def test_scan_isolation_records_reduced_unused_coverage_on_npx_failure(
        self, tmp_path, monkeypatch
    ):
        """End to end: the raise becomes the reduced-coverage record, no potential.

        This is the scan-level outcome the missing-compiler path already
        produces through ``_run_phases`` isolation; the npx invocation
        failure must land in the same record rather than publish a clean
        ``unused`` potential against the discovered file count.
        """
        from amussis.engine.scan import PHASE_FAILURE_REASON, _run_phases
        from amussis.languages._framework.base.types import DetectorPhase
        from amussis.languages.framework import make_lang_run
        from amussis.languages.typescript import TypeScriptConfig
        from amussis.languages.typescript.phases_basic import phase_unused

        _write(tmp_path, "tsconfig.json", "{}\n")
        _write(tmp_path, "src/app.ts", "const x = 1;\n")
        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda name, *_a, **_k: "/opt/bin/npx" if name == "npx" else None,
        )
        monkeypatch.setattr(ts_unused_mod, "run_bounded", self._npx_failure_run())
        lang = make_lang_run(TypeScriptConfig())
        phase = DetectorPhase(
            "Unused (tsc)", phase_unused, detector_ids=("unused",)
        )

        issues, potentials = _run_phases(tmp_path / "src", lang, [phase])

        assert issues == []
        assert potentials == {}
        recorded = lang.detector_coverage.get("unused")
        assert isinstance(recorded, dict), lang.detector_coverage
        assert recorded["status"] == "reduced"
        assert recorded["reason"] == PHASE_FAILURE_REASON
        assert any(
            w.get("detector") == "unused" and w.get("status") == "reduced"
            for w in lang.coverage_warnings
        ), lang.coverage_warnings


    def test_nonzero_exit_with_source_diagnostics_still_extracts(
        self, tmp_path, monkeypatch
    ):
        """A compiler that ran and reported diagnostics is not an invocation failure.

        tsc exits 1 whenever it reports errors; located TS diagnostics prove
        the compiler read the tree, so a run whose only diagnostics are
        non-unused source errors still yields its (empty) unused result.
        """
        _write(tmp_path, "tsconfig.json", "{}\n")
        _write(tmp_path, "src/app.ts", "const x: number = 'nope';\n")

        class _Result:
            returncode = 1
            stdout = (
                "src/app.ts(1,7): error TS2322: Type 'string' is not "
                "assignable to type 'number'.\n"
            )
            stderr = ""

        def _fake_run(*args, **kwargs):
            if "--showConfig" in args[0]:
                return subprocess.CompletedProcess(args[0], 0, "{}", "")
            return _Result()

        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda name, *_a, **_k: "/opt/bin/npx" if name == "npx" else None,
        )
        monkeypatch.setattr(ts_unused_mod, "run_bounded", _fake_run)

        entries, total = detect_unused(tmp_path / "src")
        assert entries == []
        assert total == 1


class TestTruncatedTscOutput:
    """A capped tsc stream is incomplete diagnostics, never a subset."""

    def test_truncated_diagnostics_raise_command_error(
        self, tmp_path, monkeypatch
    ):
        """Located diagnostics in a truncated prefix must not be extracted.

        The kept prefix carries a real TS6133 line; without the
        truncation check it would extract as a (partial) finding.
        Truncation fails through the same CommandError channel as an
        invocation failure instead.
        """
        _write(tmp_path, "tsconfig.json", "{}\n")
        _write(tmp_path, "src/app.ts", "const x = 1;\n")

        def _fake_run(*args, **kwargs):
            if "--showConfig" in args[0]:
                return subprocess.CompletedProcess(args[0], 0, "{}", "")
            return BoundedCompletedProcess(
                list(args[0]),
                1,
                "src/app.ts(1,7): error TS6133: 'x' is declared but its value is never read.\n",
                "",
                output_truncated=True,
            )

        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda name, *_a, **_k: "/opt/bin/npx" if name == "npx" else None,
        )
        monkeypatch.setattr(ts_unused_mod, "run_bounded", _fake_run)

        with pytest.raises(CommandError) as excinfo:
            detect_unused(tmp_path / "src")
        assert "truncated" in excinfo.value.message
        assert str(DEFAULT_MAX_OUTPUT_BYTES) in excinfo.value.message
        assert "narrow the scan scope" in excinfo.value.message
        assert "--exclude" in excinfo.value.message

    def test_truncated_show_config_degrades_to_no_references(
        self, tmp_path, monkeypatch
    ):
        """Best-effort --showConfig: a cut config stream reads as absent."""
        monkeypatch.setattr(
            ts_unused_mod,
            "resolve_tool_path",
            lambda *_a, **_k: "/opt/bin/npx",
        )

        def _truncated(*args, **kwargs):
            return BoundedCompletedProcess(
                list(args[0]), 0, '{"references": []}', "",
                stderr_truncated=True,
            )

        monkeypatch.setattr(ts_unused_mod, "run_bounded", _truncated)
        assert (
            ts_unused_mod._show_config(tmp_path, tmp_path / "tsconfig.json")
            is None
        )

        def _complete(*args, **kwargs):
            return BoundedCompletedProcess(
                list(args[0]), 0, '{"references": []}', ""
            )

        monkeypatch.setattr(ts_unused_mod, "run_bounded", _complete)
        assert (
            ts_unused_mod._show_config(tmp_path, tmp_path / "tsconfig.json")
            == '{"references": []}'
        )


class TestUntrustedTscConsent:
    """tsc spawns are gated in --untrusted-project mode, fake runner included."""

    def _fake(self, calls):
        def _fake_run(*args, **kwargs):
            calls.append(args[0])
            return subprocess.CompletedProcess(args[0], 0, "", "")

        return _fake_run

    def test_untrusted_denied_tsc_never_spawns(self, tmp_path, monkeypatch):
        from amussis.base.runtime_state import RuntimeContext, runtime_scope

        calls: list = []
        monkeypatch.setattr(
            ts_unused_mod, "resolve_tool_path", lambda *_a, **_k: "/opt/bin/npx"
        )
        monkeypatch.setattr(ts_unused_mod, "run_bounded", self._fake(calls))
        runtime = RuntimeContext(
            project_root=tmp_path,
            untrusted_project=True,
            allowed_tool_capabilities=frozenset(),
        )
        with runtime_scope(runtime), pytest.raises(CommandError) as excinfo:
            ts_unused_mod._run_tsc_unused_check(
                tmp_path, tmp_path / "tsconfig.json"
            )
        assert calls == []
        assert "--allow-tool-execution executes_project_tool" in excinfo.value.message
        assert "--allow-tool-execution reads_project_config" in excinfo.value.message

    def test_untrusted_partial_allow_still_refuses_tsc(self, tmp_path, monkeypatch):
        from amussis.base.runtime_state import RuntimeContext, runtime_scope

        calls: list = []
        monkeypatch.setattr(
            ts_unused_mod, "resolve_tool_path", lambda *_a, **_k: "/opt/bin/npx"
        )
        monkeypatch.setattr(ts_unused_mod, "run_bounded", self._fake(calls))
        runtime = RuntimeContext(
            project_root=tmp_path,
            untrusted_project=True,
            allowed_tool_capabilities=frozenset({"executes_project_tool"}),
        )
        with runtime_scope(runtime), pytest.raises(CommandError) as excinfo:
            ts_unused_mod._run_tsc_unused_check(
                tmp_path, tmp_path / "tsconfig.json"
            )
        assert calls == []
        assert "--allow-tool-execution reads_project_config" in excinfo.value.message

    def test_untrusted_allowed_tsc_spawns_existing_runner(self, tmp_path, monkeypatch):
        from amussis.base.runtime_state import RuntimeContext, runtime_scope

        calls: list = []
        monkeypatch.setattr(
            ts_unused_mod, "resolve_tool_path", lambda *_a, **_k: "/opt/bin/npx"
        )
        monkeypatch.setattr(ts_unused_mod, "run_bounded", self._fake(calls))
        runtime = RuntimeContext(
            project_root=tmp_path,
            untrusted_project=True,
            allowed_tool_capabilities=frozenset(
                {"executes_project_tool", "reads_project_config"}
            ),
        )
        with runtime_scope(runtime):
            result = ts_unused_mod._run_tsc_unused_check(
                tmp_path, tmp_path / "tsconfig.json"
            )
        assert len(calls) == 1
        assert result.returncode == 0

    def test_untrusted_show_config_never_spawns(self, tmp_path, monkeypatch):
        from amussis.base.runtime_state import RuntimeContext, runtime_scope

        calls: list = []
        monkeypatch.setattr(ts_unused_mod, "run_bounded", self._fake(calls))
        runtime = RuntimeContext(
            project_root=tmp_path, untrusted_project=True,
            allowed_tool_capabilities=frozenset(),
        )
        with runtime_scope(runtime):
            shown = ts_unused_mod._show_config(tmp_path, tmp_path / "tsconfig.json")
        assert shown is None
        assert calls == []

    def test_untrusted_detect_unused_refuses_before_any_temp_write(
        self, tmp_path, monkeypatch
    ):
        """Consent refusal precedes even external temp creation and showConfig."""
        from amussis.base.runtime_state import RuntimeContext, runtime_scope

        _write(
            tmp_path,
            "tsconfig.json",
            json.dumps({"references": [{"path": "./tsconfig.lib.json"}]}),
        )
        _write(tmp_path, "src/app.ts", "const unused = 1;\n")
        sentinel = _write(
            tmp_path, "tsconfig.amussis.json", '{"sentinel": true}\n'
        )
        before = _tree_snapshot(tmp_path)
        calls: list = []
        temp_calls: list = []

        def _bomb_temp(*args, **kwargs):
            temp_calls.append((args, kwargs))
            raise AssertionError("temp dir created before consent refusal")

        def _fake_run(*args, **kwargs):
            calls.append(args[0])
            return subprocess.CompletedProcess(args[0], 0, "{}", "")

        monkeypatch.setattr(ts_unused_mod, "TemporaryDirectory", _bomb_temp)
        monkeypatch.setattr(ts_unused_mod, "run_bounded", _fake_run)
        runtime = RuntimeContext(
            project_root=tmp_path,
            untrusted_project=True,
            allowed_tool_capabilities=frozenset(),
        )
        with runtime_scope(runtime), pytest.raises(CommandError) as excinfo:
            detect_unused(tmp_path)

        assert calls == []
        assert temp_calls == []
        assert "tool execution refused" in excinfo.value.message
        assert sentinel.read_text(encoding="utf-8") == '{"sentinel": true}\n'
        assert _tree_snapshot(tmp_path) == before
