"""`make install-hooks` / `make setup` must work in a linked git worktree.

In a linked worktree ``.git`` is a *file* pointing at the common gitdir, so the
old recipe's ``mkdir -p .git/hooks`` failed with "Not a directory" and
``make setup`` never reached its install step. The directory is resolved with
``git rev-parse --git-path hooks`` now, which also honours ``core.hooksPath``.

The fixture builds a throwaway repository plus worktree under ``tmp_path``; it
never writes to this checkout's gitdir.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from amussis.tests._git_test_support import git_env

REPO_ROOT = Path(__file__).resolve().parents[3]
MAKEFILE = REPO_ROOT / "Makefile"
HOOK_NAMES = ("pre-commit",)


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
        encoding="utf-8",
        env=git_env(),
    )


def _resolved_hooks_dir(worktree: Path) -> Path:
    raw = _git(worktree, "rev-parse", "--git-path", "hooks").stdout.strip()
    hooks = Path(raw)
    return hooks if hooks.is_absolute() else worktree / hooks


@pytest.fixture
def linked_worktree(tmp_path: Path) -> Path:
    if shutil.which("git") is None or shutil.which("make") is None:
        pytest.skip("git and make are required")
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test")
    (repo / "marker").write_text("x\n", encoding="utf-8")
    _git(repo, "add", "marker")
    _git(repo, "commit", "-qm", "init")

    worktree = tmp_path / "worktree"
    _git(repo, "worktree", "add", "-q", "--detach", str(worktree))
    shutil.copy(MAKEFILE, worktree / "Makefile")
    (worktree / ".githooks").mkdir()
    for name in HOOK_NAMES:
        shutil.copy(REPO_ROOT / ".githooks" / name, worktree / ".githooks" / name)
    return worktree


def test_install_hooks_resolves_the_common_gitdir(linked_worktree: Path) -> None:
    assert (linked_worktree / ".git").is_file(), "fixture must be a linked worktree"
    hooks_dir = _resolved_hooks_dir(linked_worktree)

    result = subprocess.run(
        ["make", "install-hooks"],
        cwd=linked_worktree,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )

    assert result.returncode == 0, result.stderr
    for name in HOOK_NAMES:
        installed = hooks_dir / name
        source = REPO_ROOT / ".githooks" / name
        assert installed.is_file(), f"{name} was not installed in {hooks_dir}"
        assert installed.read_bytes() == source.read_bytes(), (
            f"installed {name} does not match .githooks/{name}"
        )
        if os.name == "posix":
            assert installed.stat().st_mode & 0o111, f"{name} is not executable"


def test_setup_dry_run_uses_the_same_resolved_hooks_dir(linked_worktree: Path) -> None:
    """``setup`` depends on ``install-hooks``; the recipe it would run is fixed.

    ``make -n`` prints the commands without executing them, so the pip install
    that ``setup`` also runs stays out of the test.
    """
    hooks_dir = _resolved_hooks_dir(linked_worktree)

    result = subprocess.run(
        ["make", "-n", "setup"],
        cwd=linked_worktree,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )

    assert result.returncode == 0, result.stderr
    assert f'mkdir -p "{hooks_dir.as_posix()}"' in result.stdout
    assert "mkdir -p .git/hooks" not in result.stdout
