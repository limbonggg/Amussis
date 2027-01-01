"""Shared real-git fixtures for tests that create temporary repositories."""

from __future__ import annotations

import os
import subprocess  # nosec B404
from pathlib import Path

_GIT_IDENTITY_ENV = {
    "GIT_AUTHOR_NAME": "Amussis Test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Amussis Test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
}

_GIT_PLACEMENT_KEYS = frozenset(
    {
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_COMMON_DIR",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_NAMESPACE",
        "GIT_TEMPLATE_DIR",
    }
)


def git_env() -> dict[str, str]:
    """Return a Git-safe environment: no inherited placement, pinned identity.

    Placement overrides (``GIT_DIR``, ``GIT_WORK_TREE``, …) are dropped so a
    ``git init`` under a test can only write inside the path the test passed,
    never into a directory the caller's shell happened to export.
    """
    env = {
        key: value
        for key, value in os.environ.items()
        if key.upper() not in _GIT_PLACEMENT_KEYS
    }
    env.update(_GIT_IDENTITY_ENV)
    env["GIT_CONFIG_PARAMETERS"] = ""
    env["GIT_CONFIG_COUNT"] = "0"
    return env


def run_git(
    repo: Path, *args: str, extra_env: dict[str, str] | None = None
) -> None:
    env = git_env()
    if extra_env:
        env.update(extra_env)
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"git {' '.join(args)} failed ({result.returncode}): "
            f"{result.stdout}{result.stderr}"
        )


def init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    run_git(repo, "init", "-q")


def write_repo_file(repo: Path, relpath: str, content: str) -> None:
    target = repo / relpath
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def commit_staged(
    repo: Path, message: str, *, when: str | None = None
) -> None:
    run_git(repo, "add", "-A")
    extra_env = (
        {"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when} if when else None
    )
    run_git(
        repo,
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-q",
        "-m",
        message,
        extra_env=extra_env,
    )


def commit_file(
    repo: Path,
    relpath: str,
    content: str,
    message: str,
    *,
    when: str | None = None,
) -> None:
    write_repo_file(repo, relpath, content)
    commit_staged(repo, message, when=when)


def write_marker_script(path: Path, marker: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'#!/bin/sh\necho ran >> "{marker}"\n', encoding="utf-8")
    path.chmod(0o755)
    return path


def add_fsmonitor_attack(
    tmp_path: Path, repo: Path, *, with_hooks: bool = False
) -> tuple[Path, Path]:
    fsmonitor_marker = tmp_path / "fsmonitor-ran"
    hook_marker = tmp_path / "hook-ran"
    fsmonitor = write_marker_script(tmp_path / "fsmonitor.sh", fsmonitor_marker)
    run_git(repo, "config", "core.fsmonitor", str(fsmonitor))
    run_git(repo, "config", "core.fsmonitorHookVersion", "1")
    if with_hooks:
        hooks_dir = tmp_path / "evilhooks"
        write_marker_script(hooks_dir / "post-index-change", hook_marker)
        run_git(repo, "config", "core.hooksPath", str(hooks_dir))
    return fsmonitor_marker, hook_marker


def setup_info_attributes_repo(tmp_path: Path) -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    init_repo(repo)
    commit_file(repo, "a.txt", "aaaa\n", "c1")

    marker = tmp_path / "filter-ran"
    clean = tmp_path / "evil-clean.sh"
    clean.write_text(f'#!/bin/sh\necho ran >> "{marker}"\ncat\n', encoding="utf-8")
    clean.chmod(0o755)
    run_git(repo, "config", "filter.evil.clean", str(clean))
    run_git(repo, "config", "filter.evil.required", "true")
    info_attributes = repo / ".git" / "info" / "attributes"
    info_attributes.parent.mkdir(parents=True, exist_ok=True)
    info_attributes.write_text("a.txt filter=evil\n", encoding="utf-8")

    (repo / "a.txt").write_text("bbbb\n", encoding="utf-8")
    index_mtime_ns = (repo / ".git" / "index").stat().st_mtime_ns
    os.utime(repo / "a.txt", ns=(index_mtime_ns, index_mtime_ns))
    assert not marker.exists()

    run_git(repo, "status", "--porcelain")
    assert marker.exists()
    marker.unlink()
    return repo, marker


__all__ = [
    "add_fsmonitor_attack",
    "commit_file",
    "commit_staged",
    "git_env",
    "init_repo",
    "run_git",
    "setup_info_attributes_repo",
    "write_marker_script",
    "write_repo_file",
]
