"""Gitignore-respecting discovery: pins for the git-classified filter.

The filter must come from git itself (``ls-files --others --ignored``),
so these pins exercise the real subprocess against hermetic repositories:
ignored files vanish, untracked files stay, force-tracked files matching
a pattern stay, and a non-git tree is untouched.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from amussis.base.config import CONFIG_SCHEMA, ConfigView, OPERATOR_SCOPE_KEYS, load_config
from amussis.base.discovery import source as source_mod
from amussis.base.discovery.source import (
    SourceDiscoveryOptions,
    clear_source_file_cache_for_tests,
    file_cache_scope,
    find_js_ts_and_tsx_files,
    find_py_files,
    find_source_files,
    find_sql_files,
    find_ts_and_tsx_files,
    find_tsx_files,
    get_respect_gitignore,
    set_respect_gitignore,
)
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.tests._git_test_support import git_env

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(root), *args],
        check=True,
        capture_output=True,
        timeout=30,
        env=git_env(),
    )


@pytest.fixture()
def git_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A hermetic git worktree at tmp_path, also the project root."""
    empty_global = tmp_path / "gitconfig-empty"
    empty_global.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty_global))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for name in (
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_COMMON_DIR",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_NAMESPACE",
        "GIT_TEMPLATE_DIR",
    ):
        monkeypatch.delenv(name, raising=False)
    _git(tmp_path, "init", "-q", ".")
    ctx = RuntimeContext(project_root=tmp_path)
    with runtime_scope(ctx):
        clear_source_file_cache_for_tests()
        yield tmp_path
        clear_source_file_cache_for_tests()


def _write(root: Path, rel: str, text: str = "x = 1\n") -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_gitignored_excluded_untracked_nonignored_scanned(git_repo: Path) -> None:
    _write(git_repo, ".gitignore", ".agents/\nignored.py\n")
    _write(git_repo, ".agents/bad.py")
    _write(git_repo, ".agents/deep/bad2.py")
    _write(git_repo, "ignored.py")
    _write(git_repo, "src/main.py")
    _write(git_repo, "src/new_untracked.py")

    assert find_py_files(git_repo) == ["src/main.py", "src/new_untracked.py"]


def test_force_tracked_file_matching_pattern_still_scanned(git_repo: Path) -> None:
    _write(git_repo, ".gitignore", "forced.py\n")
    _write(git_repo, "forced.py")
    _write(git_repo, "plain.py")
    _git(git_repo, "add", "-f", "forced.py", ".gitignore", "plain.py")
    _git(
        git_repo,
        "-c",
        "user.name=Amussis Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-q",
        "-m",
        "fixture",
    )

    # Tracked files cannot be ignored: git's --others listing never
    # reports forced.py, so discovery keeps it.
    assert find_py_files(git_repo) == ["forced.py", "plain.py"]


def test_non_git_tree_is_unfiltered(tmp_path: Path, set_project_root: Path) -> None:
    _write(tmp_path, ".gitignore", "ignored.py\n")
    _write(tmp_path, "ignored.py")
    _write(tmp_path, "kept.py")

    assert find_py_files(tmp_path) == ["ignored.py", "kept.py"]


def test_opt_out_via_options_and_runtime(git_repo: Path) -> None:
    _write(git_repo, ".gitignore", "ignored.py\n")
    _write(git_repo, "ignored.py")
    _write(git_repo, "kept.py")

    assert find_source_files(
        git_repo, [".py"], SourceDiscoveryOptions(respect_gitignore=False)
    ) == ["ignored.py", "kept.py"]

    set_respect_gitignore(False)
    try:
        assert get_respect_gitignore() is False
        assert find_py_files(git_repo) == ["ignored.py", "kept.py"]
    finally:
        set_respect_gitignore(True)
    assert find_py_files(git_repo) == ["kept.py"]


def test_config_key_is_project_scoped_with_opt_out(git_repo: Path) -> None:
    assert "respect_gitignore" not in OPERATOR_SCOPE_KEYS
    assert CONFIG_SCHEMA["respect_gitignore"].default is True
    assert ConfigView.from_mapping({}).respect_gitignore is True
    assert ConfigView.from_mapping({"respect_gitignore": False}).respect_gitignore is False

    _write(git_repo, ".gitignore", "ignored.py\n")
    _write(git_repo, "ignored.py")
    _write(git_repo, "kept.py")

    config_dir = git_repo / ".amussis"
    config_dir.mkdir(parents=True, exist_ok=True)
    config_path = config_dir / "config.json"
    config_path.write_text('{"respect_gitignore": false}\n', encoding="utf-8")
    loaded = load_config(config_path)
    assert loaded["respect_gitignore"] is False

    import amussis.cli as cli_mod

    cli_mod._apply_gitignore_preference(loaded)
    try:
        assert find_py_files(git_repo) == ["ignored.py", "kept.py"]
    finally:
        set_respect_gitignore(True)


@pytest.mark.parametrize(
    ("wrapper", "exts"),
    [
        (find_ts_and_tsx_files, [".ts", ".tsx"]),
        (find_tsx_files, [".tsx"]),
        (find_sql_files, [".sql"]),
        (find_js_ts_and_tsx_files, [".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"]),
        (find_py_files, [".py"]),
    ],
)
def test_find_wrappers_match_find_source_files(
    tmp_path: Path, set_project_root: Path, wrapper, exts: list[str]
) -> None:
    """Each ``find_*`` wrapper returns exactly what ``find_source_files``
    returns for its extensions, with and without an explicit runtime."""
    for name in ("a.ts", "a.tsx", "a.js", "a.jsx", "a.mjs", "a.cjs", "a.sql", "a.py"):
        _write(tmp_path, name)

    expected = find_source_files(tmp_path, exts)
    assert wrapper(tmp_path) == expected
    runtime = RuntimeContext()
    assert wrapper(tmp_path, runtime=runtime) == find_source_files(
        tmp_path, exts, runtime=runtime
    )


def test_find_wrappers_forward_runtime_to_find_source_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The collapsed wrappers pass ``runtime=`` through on every call."""
    seen: list[object] = []

    def fake_find_source_files(path, exts, *, runtime=None):
        seen.append(runtime)
        return [f"{path}:{','.join(exts)}"]

    monkeypatch.setattr(source_mod, "find_source_files", fake_find_source_files)
    runtime = RuntimeContext()
    for wrapper in (
        find_ts_and_tsx_files,
        find_tsx_files,
        find_sql_files,
        find_js_ts_and_tsx_files,
        find_py_files,
    ):
        seen.clear()
        assert wrapper(tmp_path, runtime=runtime)
        assert seen == [runtime]
        seen.clear()
        assert wrapper(tmp_path)
        assert seen == [None]


def test_subdirectory_root_applies_root_and_nested_gitignore(git_repo: Path) -> None:
    _write(git_repo, ".gitignore", "ignored_root.py\n")
    _write(git_repo, "sub/.gitignore", "ignored_sub.py\n")
    _write(git_repo, "sub/ignored_root.py")
    _write(git_repo, "sub/ignored_sub.py")
    _write(git_repo, "sub/ok.py")
    _write(git_repo, "top.py")

    assert find_py_files(git_repo / "sub") == ["sub/ok.py"]


def test_git_negation_is_respected(git_repo: Path) -> None:
    _write(git_repo, ".gitignore", "*.gen.py\n!keep.gen.py\n")
    _write(git_repo, "drop.gen.py")
    _write(git_repo, "keep.gen.py")
    _write(git_repo, "main.py")

    assert find_py_files(git_repo) == ["keep.gen.py", "main.py"]


def test_nested_repo_boundary(git_repo: Path) -> None:
    _write(git_repo, "main.py")
    nested = git_repo / "nested"
    nested.mkdir()
    _git(nested, "init", "-q", ".")
    _write(nested, ".gitignore", "nested_ignored.py\n")
    _write(nested, "nested_ignored.py")
    _write(nested, "ok.py")

    # From the parent the nested repo is never descended into (the
    # pre-existing .git prune); as scan root its own rules apply.
    assert find_py_files(git_repo) == ["main.py"]
    assert find_py_files(nested) == ["nested/ok.py"]


def test_symlinked_scan_root_still_filters(git_repo: Path) -> None:
    _write(git_repo, ".gitignore", "ignored.py\n")
    _write(git_repo, "ignored.py")
    _write(git_repo, "src/main.py")
    link = git_repo.parent / f"{git_repo.name}-link"
    try:
        os.symlink(git_repo, link)
    except OSError as exc:  # pragma: no cover - platform without symlinks
        pytest.skip(f"cannot create symlink: {exc}")
    try:
        found = find_py_files(link)
    finally:
        link.unlink()

    assert any(p.endswith("src/main.py") for p in found)
    assert not any(p.endswith("ignored.py") for p in found)


def test_symlinked_subdirectory_root_still_filters(git_repo: Path) -> None:
    _write(git_repo, ".gitignore", "ignored.py\n")
    _write(git_repo, "src/ignored.py")
    _write(git_repo, "src/main.py")
    link = git_repo.parent / f"{git_repo.name}-src-link"
    try:
        os.symlink(git_repo / "src", link)
    except OSError as exc:  # pragma: no cover - platform without symlinks
        pytest.skip(f"cannot create symlink: {exc}")
    try:
        found = find_py_files(link)
    finally:
        link.unlink()

    assert any(p.endswith("main.py") for p in found)
    assert not any(p.endswith("ignored.py") for p in found)


def test_one_git_subprocess_per_root_within_a_pass(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(git_repo, ".gitignore", "ignored.py\n")
    _write(git_repo, "ignored.py")
    _write(git_repo, "main.py")
    _write(git_repo, "lib.rs", "pub fn f() {}\n")

    import amussis.base.discovery.source as source_mod

    real_run = source_mod.run_bounded
    calls: list[list[str]] = []

    def counting_run(argv, **kwargs):  # type: ignore[no-untyped-def]
        if isinstance(argv, (list, tuple)) and "ls-files" in argv:
            calls.append(list(argv))
        return real_run(argv, **kwargs)

    monkeypatch.setattr(source_mod, "run_bounded", counting_run)

    with file_cache_scope():
        assert find_py_files(git_repo) == ["main.py"]
        assert find_source_files(git_repo, [".rs"]) == ["lib.rs"]
        assert find_py_files(git_repo) == ["main.py"]

    assert len(calls) == 1


def test_rust_finder_passes_through_filter(git_repo: Path) -> None:
    from amussis.languages.rust.support_modules import find_rust_files

    _write(git_repo, ".gitignore", ".agents/\n")
    _write(git_repo, ".agents/fixture.rs", "pub fn bad() {}\n")
    _write(git_repo, "src/lib.rs", "pub fn ok() {}\n")

    assert find_rust_files(git_repo) == ["src/lib.rs"]


def test_repo_without_ignored_files_scans_everything(git_repo: Path) -> None:
    _write(git_repo, "a.py")
    _write(git_repo, "dir/b.py")

    assert find_py_files(git_repo) == ["a.py", "dir/b.py"]


def _commit_tracked(root: Path, *paths: str) -> None:
    _git(root, "add", "-f", *paths)
    _git(
        root,
        "-c",
        "user.name=Amussis Test",
        "-c",
        "user.email=test@example.invalid",
        "commit",
        "-q",
        "-m",
        "fixture",
    )


def test_ignored_directories_are_pruned_not_descended(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(git_repo, ".gitignore", "target/\n.agents/\n")
    _write(git_repo, "target/a.py")
    _write(git_repo, "target/sub/b.py")
    _write(git_repo, "target/sub/deep/c.py")
    _write(git_repo, ".agents/corpus/x.py")
    _write(git_repo, ".agents/corpus/deep/y.py")
    _write(git_repo, "src/main.py")

    real_scandir = os.scandir
    visited: list[str] = []

    def recording_scandir(path: str | os.PathLike[str] = "."):  # type: ignore[override]
        visited.append(os.fspath(path))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", recording_scandir)

    assert find_py_files(git_repo) == ["src/main.py"]

    # The recorder must be live (os.walk opened the scan root), otherwise
    # the non-descent assertions below would pass vacuously.
    assert str(git_repo) in visited
    for ignored_dir in (git_repo / "target", git_repo / ".agents"):
        prefix = str(ignored_dir) + os.sep
        assert not any(
            seen == str(ignored_dir) or seen.startswith(prefix) for seen in visited
        ), f"walk descended into ignored tree {ignored_dir}"


def test_git_failure_warns_visibly_and_scans_unfiltered(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _write(git_repo, ".gitignore", "ignored.py\n")
    _write(git_repo, "ignored.py")
    _write(git_repo, "kept.py")
    # A bogus GIT_DIR makes the real git subprocess fail (rc != 0), the
    # same degradation class as dubious ownership in a sandbox.
    monkeypatch.setenv("GIT_DIR", str(git_repo / "missing-gitdir"))

    with caplog.at_level(logging.WARNING, logger="amussis.base.discovery.source"):
        found = find_py_files(git_repo)

    assert found == ["ignored.py", "kept.py"]
    warnings = [
        record
        for record in caplog.records
        if record.levelno == logging.WARNING
        and record.name == "amussis.base.discovery.source"
    ]
    assert warnings, "git failure degraded silently (no WARNING record)"
    assert "gitignore" in warnings[0].getMessage().lower()


def test_git_timeout_warns_visibly_and_scans_unfiltered(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _write(git_repo, ".gitignore", "ignored.py\n")
    _write(git_repo, "ignored.py")
    _write(git_repo, "kept.py")

    import amussis.base.discovery.source as source_mod

    real_run = source_mod.run_bounded

    def timing_out_run(argv, **kwargs):  # type: ignore[no-untyped-def]
        if isinstance(argv, (list, tuple)) and "ls-files" in argv:
            raise subprocess.TimeoutExpired(cmd=list(argv), timeout=15)
        return real_run(argv, **kwargs)

    monkeypatch.setattr(source_mod, "run_bounded", timing_out_run)

    with caplog.at_level(logging.WARNING, logger="amussis.base.discovery.source"):
        found = find_py_files(git_repo)

    assert found == ["ignored.py", "kept.py"]
    warnings = [
        record
        for record in caplog.records
        if record.levelno == logging.WARNING
        and record.name == "amussis.base.discovery.source"
    ]
    assert warnings, "git timeout degraded silently (no WARNING record)"
    assert "gitignore" in warnings[0].getMessage().lower()


def test_git_unsafe_shim_warns_visibly_and_scans_unfiltered(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _write(git_repo, ".gitignore", "ignored.py\n")
    _write(git_repo, "ignored.py")
    _write(git_repo, "kept.py")

    import amussis.base.discovery.source as source_mod
    from amussis.base.exec_resolution import UnsafeToolInvocationError

    real_run = source_mod.run_bounded

    def unsafe_run(argv, **kwargs):  # type: ignore[no-untyped-def]
        if isinstance(argv, (list, tuple)) and "ls-files" in argv:
            raise UnsafeToolInvocationError(
                "batch shim invocation refused: argv[1] contains '&'"
            )
        return real_run(argv, **kwargs)

    monkeypatch.setattr(source_mod, "run_bounded", unsafe_run)

    with caplog.at_level(logging.WARNING, logger="amussis.base.discovery.source"):
        found = find_py_files(git_repo)

    assert found == ["ignored.py", "kept.py"]
    warnings = [
        record
        for record in caplog.records
        if record.levelno == logging.WARNING
        and record.name == "amussis.base.discovery.source"
    ]
    assert warnings, "git unsafe shim degraded silently (no WARNING record)"
    assert "gitignore" in warnings[0].getMessage().lower()


def test_git_truncated_listing_warns_and_scans_unfiltered(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A capped ``ls-files -z`` listing must not filter on a partial list."""
    _write(git_repo, ".gitignore", "ignored.py\n")
    _write(git_repo, "ignored.py")
    _write(git_repo, "kept.py")

    import amussis.base.discovery.source as source_mod
    from amussis.base.process_runner import BoundedCompletedProcess

    def truncated_run(argv, **kwargs):  # type: ignore[no-untyped-def]
        assert kwargs["text"] is False
        return BoundedCompletedProcess(
            argv, 0, b"ignored.py\x00", b"", output_truncated=True
        )

    monkeypatch.setattr(source_mod, "run_bounded", truncated_run)

    with caplog.at_level(logging.WARNING, logger="amussis.base.discovery.source"):
        found = find_py_files(git_repo)

    assert found == ["ignored.py", "kept.py"]
    warnings = [
        record
        for record in caplog.records
        if record.levelno == logging.WARNING
        and record.name == "amussis.base.discovery.source"
    ]
    assert warnings, "truncated git listing degraded silently (no WARNING record)"
    assert "gitignore" in warnings[0].getMessage().lower()


def test_ls_files_cap_is_raised_and_truncation_stays_loud(
    git_repo: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The listing cap reaches the runner; over-cap degrades visibly."""
    _write(git_repo, ".gitignore", "ignored.py\n")
    _write(git_repo, "ignored.py")
    _write(git_repo, "kept.py")

    import amussis.base.discovery.source as source_mod
    from amussis.base.process_runner import BoundedCompletedProcess

    captured: dict[str, object] = {}

    def capped_run(argv, **kwargs):  # type: ignore[no-untyped-def]
        captured["cap"] = kwargs["max_output_bytes"]
        payload = b"ignored.py\x00"
        cap = kwargs["max_output_bytes"]
        return BoundedCompletedProcess(
            argv, 0, payload[:cap], b"", output_truncated=len(payload) > cap
        )

    monkeypatch.setattr(source_mod, "run_bounded", capped_run)

    monkeypatch.setattr(source_mod, "LARGE_MAX_OUTPUT_BYTES", 1024)
    assert find_py_files(git_repo) == ["kept.py"]
    assert captured["cap"] == 1024

    monkeypatch.setattr(source_mod, "LARGE_MAX_OUTPUT_BYTES", 4)
    with caplog.at_level(logging.WARNING, logger="amussis.base.discovery.source"):
        assert find_py_files(git_repo) == ["ignored.py", "kept.py"]
    assert captured["cap"] == 4
    messages = [
        record.getMessage().lower()
        for record in caplog.records
        if record.levelno == logging.WARNING
    ]
    assert any("gitignore" in msg and "size cap" in msg for msg in messages)


def test_force_tracked_inside_ignored_dir_still_scanned(git_repo: Path) -> None:
    _write(git_repo, ".gitignore", "target/\n")
    _write(git_repo, "target/forced.py")
    _write(git_repo, "target/drop.py")
    _write(git_repo, "target/sub/nested.py")
    _write(git_repo, "target/sub/deep/x.py")
    _write(git_repo, "keep.py")
    _commit_tracked(git_repo, "target/forced.py", ".gitignore")

    # Pruning must never swallow a tracked file: git only collapses a
    # directory (``target/sub/``) when its whole subtree is untracked and
    # ignored, and never reports the tracked ``target/forced.py``.
    from amussis.base.discovery.source import _git_ignored_relpaths

    ignored = _git_ignored_relpaths(git_repo)
    assert ignored is not None
    assert "target/" not in ignored
    assert "target/forced.py" not in ignored

    assert find_py_files(git_repo) == ["keep.py", "target/forced.py"]


def test_git_ignored_relpaths_ignores_repo_fsmonitor_config(git_repo: Path) -> None:
    """Repo-local ``core.fsmonitor`` must not execute under ``ls-files``."""
    _write(git_repo, ".gitignore", "ignored.py\n")
    _write(git_repo, "ignored.py")
    _write(git_repo, "keep.py")
    _commit_tracked(git_repo, ".gitignore", "keep.py")

    marker = git_repo / "fsmonitor-ran"
    fsmonitor = git_repo / "evil-fsmonitor.sh"
    fsmonitor.write_text(f'#!/bin/sh\necho ran >> "{marker}"\n', encoding="utf-8")
    fsmonitor.chmod(0o755)
    _git(git_repo, "config", "core.fsmonitor", str(fsmonitor))
    _git(git_repo, "config", "core.fsmonitorHookVersion", "1")

    from amussis.base.discovery.source import _git_ignored_relpaths

    ignored = _git_ignored_relpaths(git_repo)

    assert ignored is not None
    assert "ignored.py" in ignored
    assert not marker.exists()


def test_staged_tracked_inside_ignored_dir_still_scanned(git_repo: Path) -> None:
    _write(git_repo, ".gitignore", "target/\n")
    _write(git_repo, "target/forced_staged.py")
    _write(git_repo, "target/untracked.py")
    _write(git_repo, "keep.py")
    _git(git_repo, "add", "-f", "target/forced_staged.py", ".gitignore")

    assert find_py_files(git_repo) == ["keep.py", "target/forced_staged.py"]


def test_tracked_deep_inside_ignored_dir_still_scanned(git_repo: Path) -> None:
    _write(git_repo, ".gitignore", "target/\n")
    _write(git_repo, "target/sub/deep/forced.py")
    _write(git_repo, "target/a.py")
    _write(git_repo, "target/sub/b.py")
    _write(git_repo, "target/other/c.py")
    _write(git_repo, "keep.py")
    _commit_tracked(git_repo, "target/sub/deep/forced.py", ".gitignore")

    assert find_py_files(git_repo) == ["keep.py", "target/sub/deep/forced.py"]


def test_tracked_inside_ignored_dir_under_subdirectory_root(git_repo: Path) -> None:
    _write(git_repo, ".gitignore", "target/\n")
    _write(git_repo, "sub/target/forced.py")
    _write(git_repo, "sub/target/drop.py")
    _write(git_repo, "sub/target/deep/x.py")
    _write(git_repo, "sub/ok.py")
    _commit_tracked(git_repo, "sub/target/forced.py", ".gitignore", "sub/ok.py")

    assert find_py_files(git_repo / "sub") == ["sub/ok.py", "sub/target/forced.py"]


def test_reincluded_file_under_dir_star_pattern_still_scanned(git_repo: Path) -> None:
    _write(git_repo, ".gitignore", "target/*\n!target/keep.py\n")
    _write(git_repo, "target/drop.py")
    _write(git_repo, "target/keep.py")
    _write(git_repo, "target/sub/nested.py")
    _write(git_repo, "top.py")

    assert find_py_files(git_repo) == ["target/keep.py", "top.py"]
