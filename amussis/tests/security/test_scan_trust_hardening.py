"""Scan-trust pins: cargo build warning, tool resolution, progression door."""

from __future__ import annotations

import argparse
import io
import json
import os
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from amussis.app.commands.scan import preflight as scan_preflight_mod
from amussis.base.discovery.paths import is_within
from amussis.base.discovery.source import _git_ignored_relpaths, find_py_files
from amussis.base.exec_resolution import cmd_exe_path
from amussis.base.process_runner import BoundedCompletedProcess
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.engine._state.progression_io import append_progression_event
from amussis.engine.detectors import jscpd_adapter
from amussis.languages._framework.generic_parts.tool_runner import (
    resolve_command_argv,
    run_tool_result,
)
from amussis.languages.typescript.detectors import knip_adapter, unused as ts_unused


def _executable(path: Path, body: str = "exit 0\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}")
    path.chmod(0o755)
    return path


# ---------------------------------------------------------------- Cargo build execution warning


def test_preflight_warns_on_build_rs_and_proc_macro_and_cargo_config(
    tmp_path: Path, capsys
) -> None:
    crate = tmp_path / "crate-a"
    crate.mkdir()
    (crate / "Cargo.toml").write_text(
        '[package]\nname = "crate-a"\nversion = "0.1.0"\nedition = "2021"\n[lib]\nproc-macro = true\n',
        encoding="utf-8",
    )
    (crate / "build.rs").write_text("fn main() {}\n", encoding="utf-8")
    (tmp_path / "Cargo.toml").write_text(
        '[workspace]\nmembers = ["crate-a"]\n', encoding="utf-8"
    )
    cargo_dir = tmp_path / ".cargo"
    cargo_dir.mkdir()
    (cargo_dir / "config.toml").write_text("[build]\n", encoding="utf-8")

    scan_preflight_mod.warn_cargo_build_execution(tmp_path)

    err = capsys.readouterr().err
    combined = err + capsys.readouterr().out if False else err
    # warn goes to stderr via print(file=sys.stderr); also accept stdout capture
    out = capsys.readouterr().out
    text = combined + out
    assert "build.rs" in text
    assert "proc-macro" in text
    assert ".cargo/config.toml" in text.replace("\\", "/")


def _cargo_fixture(root: Path) -> None:
    (root / "Cargo.toml").write_text(
        '[package]\nname = "crate-a"\nversion = "0.1.0"\nedition = "2021"\n',
        encoding="utf-8",
    )
    (root / "build.rs").write_text("fn main() {}\n", encoding="utf-8")


def test_preflight_untrusted_without_grant_says_build_code_will_not_execute(
    tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An --untrusted-project run warns that Cargo phases will refuse."""
    import argparse

    from amussis.base.runtime_state import RuntimeContext, runtime_scope

    _cargo_fixture(tmp_path)
    for name in (
        "AMUSSIS_UNTRUSTED_PROJECT",
        "AMUSSIS_ALLOW_TOOL_EXECUTION",
    ):
        monkeypatch.delenv(name, raising=False)
    args = argparse.Namespace(untrusted_project=True, allow_tool_execution=None)
    with runtime_scope(RuntimeContext()):
        scan_preflight_mod.warn_cargo_build_execution(tmp_path, args=args)
    err = capsys.readouterr().err.lower()
    assert "will not execute" in err
    assert "tool_execution_refused" in err
    assert "will compile and execute repository build code" not in err


def test_preflight_untrusted_with_full_grant_says_will_compile(
    tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Explicit reads_project_config + executes_project_build restores execution."""
    import argparse

    from amussis.base.runtime_state import RuntimeContext, runtime_scope

    _cargo_fixture(tmp_path)
    for name in (
        "AMUSSIS_UNTRUSTED_PROJECT",
        "AMUSSIS_ALLOW_TOOL_EXECUTION",
    ):
        monkeypatch.delenv(name, raising=False)
    args = argparse.Namespace(
        untrusted_project=True,
        allow_tool_execution=["reads_project_config", "executes_project_build"],
    )
    with runtime_scope(RuntimeContext()):
        scan_preflight_mod.warn_cargo_build_execution(tmp_path, args=args)
    err = capsys.readouterr().err.lower()
    assert "will compile and execute repository build code" in err


def test_preflight_partial_grant_still_refuses(tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch) -> None:
    """A partial grant is not enough: both Cargo capabilities are required."""
    import argparse

    from amussis.base.runtime_state import RuntimeContext, runtime_scope

    _cargo_fixture(tmp_path)
    for name in (
        "AMUSSIS_UNTRUSTED_PROJECT",
        "AMUSSIS_ALLOW_TOOL_EXECUTION",
    ):
        monkeypatch.delenv(name, raising=False)
    args = argparse.Namespace(
        untrusted_project=True,
        allow_tool_execution=["executes_project_build"],
    )
    with runtime_scope(RuntimeContext()):
        scan_preflight_mod.warn_cargo_build_execution(tmp_path, args=args)
    err = capsys.readouterr().err.lower()
    assert "will not execute" in err
    assert "will compile and execute repository build code" not in err


def test_preflight_silent_without_rust_build_surface(tmp_path: Path, capsys) -> None:
    (tmp_path / "main.py").write_text("x = 1\n", encoding="utf-8")
    scan_preflight_mod.warn_cargo_build_execution(tmp_path)
    captured = capsys.readouterr()
    assert "build.rs" not in captured.out + captured.err


def test_trust_and_readme_document_cargo_build_execution() -> None:
    root = Path(__file__).resolve().parents[3]
    trust = (root / "docs" / "reference" / "trust.md").read_text(encoding="utf-8")
    readme = (root / "README.md").read_text(encoding="utf-8")
    for doc in (trust, readme):
        lowered = doc.lower()
        assert "build.rs" in lowered
        assert "proc-macro" in lowered
        assert "cargo check" in lowered


# ---------------------------------------------------------------- Tool resolution outside the scan root


def test_resolve_command_argv_never_resolves_inside_scan_root(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _executable(repo / "mytool", "echo hijacked\n")
    tools = tmp_path / "tools"
    safe = _executable(tools / "mytool")
    hostile_path = os.pathsep.join([str(repo), str(tools)])
    with (
        patch.dict(os.environ, {"PATH": hostile_path}),
        patch("amussis.languages._framework.generic_parts.tool_runner.os.name", "nt"),
    ):
        argv = resolve_command_argv("mytool --flag", scan_root=repo)
    assert argv[0] == os.path.abspath(safe)


def test_resolve_command_argv_windows_simulation_rejects_repo_binary(
    tmp_path: Path,
) -> None:
    # PATH simulation of the Windows cwd-hijack class, run off-Windows:
    # bare name + planted binary at scan root + PATH starting with scan root.
    repo = tmp_path / "repo"
    repo.mkdir()
    _executable(repo / "cargo", "echo hijacked\n")
    empty = tmp_path / "empty"
    empty.mkdir()
    with patch.dict(os.environ, {"PATH": str(empty)}):
        argv = resolve_command_argv("cargo check", scan_root=repo)
    # Must not resolve to the planted repo binary, and must refuse to
    # execute a bare unresolvable name (CreateProcess cwd-first).
    assert argv[0] != str(repo / "cargo")
    assert argv[0] == "__amussis_unresolvable__"


def test_run_tool_result_refuses_bare_unresolvable_without_executing(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    planted = _executable(repo / "cargo", "echo hijacked\n")
    empty = tmp_path / "empty"
    empty.mkdir()
    seen: dict = {}

    def fake_runner(argv, **kwargs):
        seen["argv"] = argv
        raise AssertionError("runner must not be called for unresolvable bare tool")

    with patch.dict(os.environ, {"PATH": str(empty)}):
        result = run_tool_result(
            "cargo check", repo, lambda out, p: [], run_subprocess=fake_runner
        )
    assert result.status == "error"
    assert result.error_kind == "tool_not_found"
    assert "argv" not in seen
    assert planted.exists()


def test_shell_arm_rewrites_leading_bare_tool_outside_tree(tmp_path: Path) -> None:
    # A third-party shell-meta command (unquoted ``2>&1``) still reaches
    # the shell arm, which must rewrite argv0 to the resolved outside-tree
    # path, never leave it bare for the shell's cwd-first lookup (Windows
    # CreateProcess).
    repo = tmp_path / "repo"
    repo.mkdir()
    _executable(repo / "dialyzer", "echo hijacked\n")
    tools = tmp_path / "tools"
    safe = _executable(tools / "dialyzer")
    with patch.dict(os.environ, {"PATH": os.pathsep.join([str(repo), str(tools)])}):
        argv = resolve_command_argv("dialyzer --src -r . 2>&1", scan_root=repo)
    assert argv[0] in ("/bin/sh", cmd_exe_path())
    joined = " ".join(argv)
    assert os.path.abspath(safe) in joined
    assert str(repo / "dialyzer") not in joined


def test_shell_arm_refuses_bare_unresolvable(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _executable(repo / "zig", "echo hijacked\n")
    empty = tmp_path / "empty"
    empty.mkdir()
    with patch.dict(os.environ, {"PATH": str(empty)}):
        argv = resolve_command_argv("zig build 2>&1", scan_root=repo)
    assert argv[0] == "__amussis_unresolvable__"
    # And through the runner: refused without executing anything.
    def boom(*_a, **_k):
        raise AssertionError("runner must not execute shell arm")

    with patch.dict(os.environ, {"PATH": str(empty)}):
        result = run_tool_result(
            "zig build 2>&1", repo, lambda out, p: [], run_subprocess=boom
        )
    assert result.error_kind == "tool_not_found"


def test_shell_arm_executes_spaced_path_entry(tmp_path: Path) -> None:
    # Spaced PATH dir (``C:\Program Files\...`` class): the rewritten shell
    # string must quote the resolved path or /bin/sh runs ``my`` instead.
    if os.name == "nt":
        pytest.skip("POSIX shell-arm execution pin")
    repo = tmp_path / "repo"
    repo.mkdir()
    marker = tmp_path / "marker.txt"
    tools = tmp_path / "my tools"
    _executable(tools / "mytool", f"echo ran > {marker}\n")
    with patch.dict(os.environ, {"PATH": os.pathsep.join([str(repo), str(tools)])}):
        result = run_tool_result(
            "mytool --run 2>&1", repo, lambda out, p: []
        )
    assert marker.exists(), "spaced-dir tool must execute via quoted path"
    assert result.status in ("ok", "empty")


def test_shell_arm_windows_branch_double_quotes(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    tools = tmp_path / "tools"
    safe = _executable(tools / "mytool")
    with (
        patch.dict(os.environ, {"PATH": str(tools)}),
        patch(
            "amussis.languages._framework.generic_parts.tool_runner.os.name", "nt"
        ),
    ):
        argv = resolve_command_argv("mytool --run 2>&1", scan_root=repo)
    joined = " ".join(argv)
    assert f'"{os.path.abspath(safe)}"' in joined


def test_append_refuses_symlinked_intermediate_component(tmp_path: Path) -> None:
    real = tmp_path / "real"
    (real / "sub").mkdir(parents=True)
    linkdir = tmp_path / "linkdir"
    linkdir.symlink_to(real, target_is_directory=True)
    target = linkdir / "sub" / "progression.jsonl"
    with pytest.raises(OSError):
        append_progression_event({"event_type": "x"}, path=target)
    assert not (real / "sub" / "progression.jsonl").exists()


def test_run_tool_result_uses_safe_resolution(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    tools = tmp_path / "tools"
    safe = _executable(tools / "mytool", 'echo \'[{"file":"a.py","line":1}]\'\n')
    seen: dict = {}

    def fake_runner(argv, **kwargs):
        seen["argv"] = argv
        seen["cwd"] = kwargs.get("cwd")
        return subprocess.CompletedProcess(argv, 0, stdout='[{"file":"a.py","line":1}]', stderr="")

    with patch.dict(os.environ, {"PATH": os.pathsep.join([str(repo), str(tools)])}):
        result = run_tool_result(
            "mytool --run",
            repo,
            lambda out, p: json.loads(out),
            run_subprocess=fake_runner,
        )
    assert result.status == "ok"
    assert seen["argv"][0] == os.path.abspath(safe)


def test_jscpd_npx_fallback_is_pinned() -> None:
    # Pin: the npx fallback must name an exact version, never bare latest.
    prefix = jscpd_adapter._resolve_jscpd_command()
    if prefix is None:
        pytest.skip("no jscpd/npx on this host PATH")
    text = " ".join(prefix)
    if any("npx" in Path(p).name for p in prefix):
        assert "@" in text and "jscpd@" in text
        assert "--yes jscpd " not in text + " " and not text.rstrip().endswith("--yes jscpd")


def test_jscpd_resolution_rejects_repo_local_binary(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _executable(repo / "jscpd")
    tools = tmp_path / "tools"
    safe = _executable(tools / "jscpd")
    monkeypatch.setenv("PATH", os.pathsep.join([str(repo), str(tools)]))
    # _resolve_jscpd_command takes scan_root after fix; support both signatures.
    try:
        prefix = jscpd_adapter._resolve_jscpd_command(repo)  # type: ignore[call-arg]
    except TypeError:
        prefix = jscpd_adapter._resolve_jscpd_command()  # type: ignore[no-untyped-call]
    assert prefix is not None
    assert prefix[0] == os.path.abspath(safe)


def test_git_context_resolution_rejects_repo_binary(tmp_path: Path, monkeypatch) -> None:
    from amussis.base import git_context

    repo = tmp_path / "repo"
    repo.mkdir()
    _executable(repo / "git", "echo hijacked\n")
    tools = tmp_path / "tools"
    safe = _executable(tools / "git", "exit 0\n")
    monkeypatch.setenv("PATH", os.pathsep.join([str(repo), str(tools)]))
    monkeypatch.chdir(repo)
    # git_ignored_paths runs git with cwd=repo; resolution must stay outside.
    result = git_context.git_ignored_paths(["a.txt"], cwd=str(repo))
    assert result == set()
    # Direct pin: the resolver the door uses must skip the repo copy.
    from amussis.base.exec_resolution import resolve_tool_path

    assert resolve_tool_path("git", repo) == os.path.abspath(safe)


def test_knip_and_tsc_bare_npx_resolve_outside_tree(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _executable(repo / "npx")
    tools = tmp_path / "tools"
    safe_npx = _executable(tools / "npx")
    _executable(tools / "jscpd")
    monkeypatch.setenv("PATH", os.pathsep.join([str(repo), str(tools)]))
    # knip: missing npx is a typed status; with hostile PATH first, the safe
    # npx (outside tree) must be the one used — observed via the argv handed
    # to the bounded runner. Execution moved from ``subprocess.run`` to
    # ``knip_adapter.run_bounded``; patching the old seam misses it entirely
    # and the real safe npx runs instead, whose empty stdout correctly
    # yields ``empty_output`` (knip must emit a JSON report to be ``ok``).
    seen: dict = {}

    def fake_run_bounded(argv, **kwargs):
        seen["argv"] = argv
        seen["kwargs"] = kwargs
        return BoundedCompletedProcess(argv, 0, stdout="{}", stderr="")

    (repo / "node_modules" / ".bin").mkdir(parents=True)
    _executable(repo / "node_modules" / ".bin" / "knip")
    with patch.object(knip_adapter, "run_bounded", fake_run_bounded):
        data, status, run_root = knip_adapter._run_knip(repo)
    assert status.state == "ok"
    assert data == {}
    assert run_root == repo.resolve()
    assert seen["argv"][0] == os.path.abspath(safe_npx)
    # Consent invariant: bare npx stays --no-install, never --yes.
    assert seen["argv"][1:] == [
        "--no-install",
        "knip",
        "--reporter",
        "json",
        "--no-gitignore",
    ]
    assert seen["kwargs"]["cwd"] == str(repo.resolve())
    assert Path(seen["kwargs"]["scan_root"]) == repo.resolve()

    # tsc prefix: bare npx/tsc must resolve outside the project tree.
    prefix = ts_unused._tsc_prefix(repo)
    assert prefix[0] == os.path.abspath(safe_npx)


def test_source_gitignore_resolution_rejects_repo_binary(tmp_path: Path, monkeypatch) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    _executable(repo / "git", 'echo pwned > "$(dirname "$0")/pwned.txt"\n')
    tools = tmp_path / "tools"
    _executable(tools / "git", "exit 0\n")
    monkeypatch.setenv("PATH", os.pathsep.join([str(repo), str(tools)]))
    # Must not crash and must not execute the planted binary; degrade cleanly.
    result = _git_ignored_relpaths(repo)
    assert not (repo / "pwned.txt").exists(), (
        "the repo-local git binary was executed — resolution hijacked"
    )
    assert result is None or isinstance(result, frozenset), (
        f"degraded cleanly or resolved via the safe binary, got {type(result)}"
    )


# ---------------------------------------------------------------- Symlinked progression paths


def test_append_refuses_symlinked_target(tmp_path: Path) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("ORIGINAL\n", encoding="utf-8")
    state = tmp_path / "state"
    state.mkdir()
    target = state / "progression.jsonl"
    target.symlink_to(outside)
    with pytest.raises(OSError):
        append_progression_event({"event_type": "x"}, path=target)
    assert outside.read_text(encoding="utf-8") == "ORIGINAL\n"


def test_append_refuses_symlinked_lock(tmp_path: Path) -> None:
    outside = tmp_path / "outside.lock"
    outside.write_text("ORIGINAL\n", encoding="utf-8")
    state = tmp_path / "state"
    state.mkdir()
    target = state / "progression.jsonl"
    lock = target.with_suffix(".jsonl.lock")
    lock.symlink_to(outside)
    with pytest.raises(OSError):
        append_progression_event({"event_type": "x"}, path=target)
    assert outside.read_text(encoding="utf-8") == "ORIGINAL\n"
    assert not target.exists()


def test_append_refuses_symlinked_parent_dir(tmp_path: Path) -> None:
    real = tmp_path / "real"
    real.mkdir()
    linkdir = tmp_path / "linkdir"
    linkdir.symlink_to(real, target_is_directory=True)
    target = linkdir / "progression.jsonl"
    with pytest.raises(OSError):
        append_progression_event({"event_type": "x"}, path=target)
    assert not (real / "progression.jsonl").exists()


def test_append_fsyncs_after_write(tmp_path: Path, monkeypatch) -> None:
    target = tmp_path / "progression.jsonl"
    calls: list[int] = []
    real_fsync = os.fsync

    def counting_fsync(fd):
        calls.append(fd)
        return real_fsync(fd)

    monkeypatch.setattr(os, "fsync", counting_fsync)
    append_progression_event({"event_type": "x"}, path=target)
    assert calls, "append must fsync before returning"
    assert load_events(target)


# ---------------------------------------------------------------- Resolved-root containment


def _write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _link(target: Path, link: Path) -> None:
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except OSError:
        pytest.skip("symlink creation unavailable")


def _remove_line(lines, _entries):
    return [line for line in lines if "remove_me" not in line], ["remove_me"]


def test_discovery_excludes_symlink_file_outside_scan_root(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _write(repo / "real.py", "real = 1\n")
    _write(repo / "src" / "code.py", "code = 1\n")
    outside = _write(tmp_path / "outside.py", "SECRET = 1\n")
    _link(outside, repo / "link.py")
    _link(repo / "real.py", repo / "inside_link.py")
    _link(repo / "real.py", repo / "src" / "link.py")

    with runtime_scope(RuntimeContext(project_root=repo)):
        # The outside-pointing link is not discovered; a link whose target
        # stays inside the scanned tree still is.
        assert find_py_files(repo) == [
            "inside_link.py",
            "real.py",
            "src/code.py",
            "src/link.py",
        ]
        # Scanning the subdirectory re-bounds containment at that root:
        # its link resolves to a sibling outside it and drops out.
        assert find_py_files(repo / "src") == ["src/code.py"]


def test_discovery_keeps_explicitly_symlinked_root(tmp_path: Path) -> None:
    real_root = tmp_path / "realroot"
    _write(real_root / "a.py", "a = 1\n")
    outside = _write(tmp_path / "outside.py", "SECRET = 1\n")
    _link(outside, real_root / "b.py")
    link_root = tmp_path / "linkroot"
    _link(real_root, link_root)

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        # The explicitly symlinked root itself is scannable; the file
        # link inside it that escapes the resolved root is not.
        assert find_py_files(link_root) == ["linkroot/a.py"]


def test_external_test_dir_symlink_outside_project_is_not_walked(
    tmp_path: Path,
) -> None:
    """A repository-shipped ``tests -> /outside`` must not be walked.

    ``external_test_dirs`` joins repository-controlled names to the project
    root; resolving before walking refuses a symlinked directory whose target
    leaves the project, so coverage never sees ``tests/secret.py``.
    """
    from amussis.languages._framework.base.shared_phases_helpers import (
        _find_external_test_files,
    )

    project = tmp_path / "project"
    project.mkdir()
    _write(project / "a.py", "a = 1\n")
    outside = tmp_path / "outside"
    _write(outside / "secret.py", 'SECRET_DATA = "topsecret"\n')
    _link(outside, project / "tests")

    class _Lang:
        external_test_dirs = ["tests"]
        test_file_extensions = (".py",)
        extensions = (".py",)

    extra = _find_external_test_files(
        project, _Lang(), get_project_root_fn=lambda: project
    )
    assert extra == set()


def test_coverage_reader_refuses_project_relative_alias_escaping_root(
    tmp_path: Path,
) -> None:
    """A project-relative coverage alias may not resolve outside the project."""
    from amussis.engine.detectors.test_coverage.io import read_coverage_file

    project = tmp_path / "project"
    project.mkdir()
    _write(project / "a.py", "a = 1\n")
    outside = tmp_path / "outside"
    _write(outside / "secret.py", 'SECRET_DATA = "topsecret"\n')
    _link(outside, project / "tests")

    with runtime_scope(RuntimeContext(project_root=project)):
        escaped = read_coverage_file("tests/secret.py", context="probe")
        inside = read_coverage_file("a.py", context="probe")
    assert not escaped.ok
    assert escaped.error_kind == "PathOutsideProject"
    assert "topsecret" not in escaped.content
    assert inside.ok


def test_discovery_excludes_symlinked_directory_outside_project_root(
    tmp_path: Path,
) -> None:
    """A walked tree never yields files under a symlinked dir leaving the root."""
    project = tmp_path / "project"
    project.mkdir()
    _write(project / "a.py", "a = 1\n")
    outside = tmp_path / "outside"
    _write(outside / "secret.py", 'SECRET_DATA = "topsecret"\n')
    _link(outside, project / "tests")

    with runtime_scope(RuntimeContext(project_root=project)):
        assert find_py_files(project) == ["a.py"]


def test_ts_fixer_refuses_dotdot_escape(tmp_path: Path) -> None:
    from amussis.languages.typescript.fixers.fixer_io import apply_fixer

    repo = tmp_path / "repo"
    repo.mkdir()
    outside = _write(tmp_path / "outside.ts", "keep\nremove_me\n")

    with runtime_scope(RuntimeContext(project_root=repo)):
        results = apply_fixer([{"file": "../outside.ts"}], _remove_line)

    assert results == []
    assert outside.read_text(encoding="utf-8") == "keep\nremove_me\n"


def test_ts_fixer_refuses_parent_symlink_escape(tmp_path: Path) -> None:
    from amussis.languages.typescript.fixers.fixer_io import apply_fixer

    repo = tmp_path / "repo"
    repo.mkdir()
    outside_dir = tmp_path / "outside_dir"
    outside = _write(outside_dir / "file.ts", "keep\nremove_me\n")
    _link(outside_dir, repo / "linkdir")

    with runtime_scope(RuntimeContext(project_root=repo)):
        results = apply_fixer([{"file": "linkdir/file.ts"}], _remove_line)

    assert results == []
    assert outside.read_text(encoding="utf-8") == "keep\nremove_me\n"


def test_ts_fixer_refuses_final_symlink_escape(tmp_path: Path) -> None:
    from amussis.languages.typescript.fixers.fixer_io import apply_fixer

    repo = tmp_path / "repo"
    repo.mkdir()
    outside = _write(tmp_path / "outside.ts", "keep\nremove_me\n")
    _link(outside, repo / "link.ts")

    with runtime_scope(RuntimeContext(project_root=repo)):
        results = apply_fixer([{"file": "link.ts"}], _remove_line)

    assert results == []
    assert outside.read_text(encoding="utf-8") == "keep\nremove_me\n"
    assert (repo / "link.ts").is_symlink()


def test_ts_fixer_still_writes_inside_project_root(tmp_path: Path) -> None:
    from amussis.languages.typescript.fixers.fixer_io import apply_fixer

    repo = tmp_path / "repo"
    relative = _write(repo / "a.ts", "keep\nremove_me\n")
    absolute = _write(repo / "b.ts", "keep\nremove_me\n")

    with runtime_scope(RuntimeContext(project_root=repo)):
        results = apply_fixer(
            [{"file": "a.ts"}, {"file": str(absolute)}], _remove_line
        )

    assert len(results) == 2
    assert relative.read_text(encoding="utf-8") == "keep\n"
    assert absolute.read_text(encoding="utf-8") == "keep\n"


def _rust_crate(root: Path, lib_content: str) -> Path:
    _write(
        root / "Cargo.toml",
        '[package]\nname = "demo-app"\nversion = "0.1.0"\nedition = "2021"\n',
    )
    return _write(root / "src" / "lib.rs", lib_content)


def test_rust_crate_import_fix_refuses_outside_escapes(tmp_path: Path) -> None:
    from amussis.languages.rust._fixers import fix_crate_imports

    repo = tmp_path / "repo"
    _rust_crate(repo, "pub fn run() {}\n")
    outside_root = tmp_path / "rout"
    original = "use demo_app::support::Thing;\npub fn run() {}\n"
    outside_lib = _rust_crate(outside_root, original)

    with runtime_scope(RuntimeContext(project_root=repo)):
        result = fix_crate_imports(
            [{"file": "../rout/src/lib.rs", "name": "crate_import::1"}]
        )
    assert result.entries == []
    assert result.skip_reasons == {"file_outside_root": 1}
    assert outside_lib.read_text(encoding="utf-8") == original

    (repo / "src" / "lib.rs").unlink()
    _link(outside_lib, repo / "src" / "lib.rs")
    with runtime_scope(RuntimeContext(project_root=repo)):
        result = fix_crate_imports(
            [{"file": "src/lib.rs", "name": "crate_import::1"}]
        )
    assert result.entries == []
    assert result.skip_reasons == {"file_outside_root": 1}
    assert outside_lib.read_text(encoding="utf-8") == original
    assert (repo / "src" / "lib.rs").is_symlink()


def test_rust_missing_features_fix_refuses_outside_manifest(tmp_path: Path) -> None:
    from amussis.languages.rust._fixers import fix_missing_features

    repo = tmp_path / "repo"
    _rust_crate(
        repo, '#[cfg(feature = "experimental")]\npub fn experiment() {}\n'
    )
    outside_root = tmp_path / "rout"
    outside_manifest = _rust_crate(outside_root, "pub fn run() {}\n")
    original = outside_manifest.read_text(encoding="utf-8")
    entry = {
        "file": "src/lib.rs",
        "name": "experimental",
        "detail": {"manifest": "../rout/Cargo.toml", "feature": "experimental"},
    }

    with runtime_scope(RuntimeContext(project_root=repo)):
        result = fix_missing_features([entry])

    assert result.entries == []
    assert result.skip_reasons == {"manifest_outside_root": 1}
    assert outside_manifest.read_text(encoding="utf-8") == original

    _link(outside_root, repo / "linkdir")
    parent_entry = {
        "file": "src/lib.rs",
        "name": "experimental",
        "detail": {"manifest": "linkdir/Cargo.toml", "feature": "experimental"},
    }
    with runtime_scope(RuntimeContext(project_root=repo)):
        result = fix_missing_features([parent_entry])

    assert result.entries == []
    assert result.skip_reasons == {"manifest_outside_root": 1}
    assert outside_manifest.read_text(encoding="utf-8") == original


def test_rust_readme_doctest_fix_refuses_parent_symlink_escape(
    tmp_path: Path,
) -> None:
    from amussis.languages.rust._fixers import fix_readme_doctests

    repo = tmp_path / "repo"
    _rust_crate(repo, "pub fn run() {}\n")
    outside_root = tmp_path / "rout"
    original = "//! Demo.\npub fn run() {}\n"
    outside_lib = _rust_crate(outside_root, original)
    _link(outside_root, repo / "linkdir")

    with runtime_scope(RuntimeContext(project_root=repo)):
        result = fix_readme_doctests(
            [{"file": "linkdir/src/lib.rs", "name": "readme_doctests"}]
        )

    assert result.entries == []
    assert result.skip_reasons == {"file_outside_root": 1}
    assert outside_lib.read_text(encoding="utf-8") == original


def test_typescript_display_remedies_use_no_install_tsc() -> None:
    from amussis.languages.typescript import TypeScriptConfig
    from amussis.languages.typescript.move import VERIFY_HINT

    assert VERIFY_HINT == "npx --no-install tsc --noEmit"
    assert TypeScriptConfig().typecheck_cmd == "npx --no-install tsc --noEmit"


def test_is_within_case_folding_for_windows_paths(monkeypatch) -> None:
    # Windows filesystems are case-insensitive; normcase is the seam
    # is_within relies on there, so simulate it off-Windows.
    monkeypatch.setattr(os.path, "normcase", lambda value: str(value).lower())
    assert is_within(Path("C:/Repo/Sub/File.ts"), Path("c:/repo"))
    assert not is_within(Path("C:/Other/File.ts"), Path("c:/repo"))


def load_events(path: Path):
    from amussis.engine._state.progression_io import load_progression

    return load_progression(path)
