"""Tests for git churn collection (amussis.base.git_churn)."""

from __future__ import annotations

import os
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

from amussis.base.git_churn import collect_file_churn


def _git_env() -> dict[str, str]:
    return {
        **os.environ,
        "GIT_AUTHOR_NAME": "Amussis Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Amussis Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
    }


def _run_git(repo: Path, *args: str, extra_env: dict[str, str] | None = None) -> None:
    env = _git_env()
    if extra_env:
        env.update(extra_env)
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )


def _commit(
    repo: Path,
    files: dict[str, str],
    message: str,
    *,
    when: str | None = None,
) -> None:
    for relpath, content in files.items():
        target = repo / relpath
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    _run_git(repo, "add", "-A")
    extra_env = (
        {"GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when} if when else None
    )
    _run_git(
        repo,
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-q",
        "-m",
        message,
        extra_env=extra_env,
    )


def _make_churn_repo(root: Path) -> Path:
    """Repo where src/a.py churns 3x, src/b.py 2x, src/c.py 1x."""
    repo = root / "repo"
    repo.mkdir(parents=True)
    _run_git(repo, "init", "-q")
    _commit(
        repo,
        {"src/a.py": "a1\n", "src/b.py": "b1\n", "src/c.py": "c1\n"},
        "commit 1",
    )
    _commit(repo, {"src/a.py": "a2\n", "src/b.py": "b2\n"}, "commit 2")
    _commit(repo, {"src/a.py": "a3\n"}, "commit 3")
    return repo


def test_collect_file_churn_counts_touches_per_file(tmp_path):
    repo = _make_churn_repo(tmp_path)

    churn = collect_file_churn(repo)

    assert churn == {"src/a.py": 3, "src/b.py": 2, "src/c.py": 1}


def test_collect_file_churn_degrades_on_non_git_dir(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "a.py").write_text("x\n", encoding="utf-8")

    assert collect_file_churn(plain) == {}


def test_collect_file_churn_degrades_on_missing_dir(tmp_path):
    assert collect_file_churn(tmp_path / "does-not-exist") == {}


def test_collect_file_churn_respects_since_window(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _run_git(repo, "init", "-q")
    # 200 days old: outside the default 90-day window, inside a 365-day one.
    # (Git's date parser accepts ISO timestamps but not relative phrasing
    # in GIT_AUTHOR_DATE, so format the offset explicitly.)
    when = (datetime.now().astimezone() - timedelta(days=200)).isoformat()
    _commit(repo, {"src/old.py": "old\n"}, "old", when=when)

    assert collect_file_churn(repo, since_days=90) == {}
    assert collect_file_churn(repo, since_days=365) == {"src/old.py": 1}


def test_collect_file_churn_times_out_to_empty(tmp_path, monkeypatch):
    """A subprocess timeout degrades churn to empty, deterministically.

    Never time-dependent: real 1ms budgets finish or don't depending on
    host load, so the TimeoutExpired raise is simulated at the spawn.
    """
    repo = _make_churn_repo(tmp_path)

    def _boom(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=["git"], timeout=0.001)

    monkeypatch.setattr("amussis.base.git_churn.subprocess.run", _boom)

    assert collect_file_churn(repo, timeout_s=0.001) == {}


def test_collect_file_churn_cached_until_head_moves(tmp_path):
    repo = _make_churn_repo(tmp_path)
    first = collect_file_churn(repo)
    second = collect_file_churn(repo)
    assert first == second == {"src/a.py": 3, "src/b.py": 2, "src/c.py": 1}

    _commit(repo, {"src/c.py": "c2\n", "src/c.py.bak": "ignored\n"}, "commit 4")
    _commit(repo, {"src/c.py": "c3\n"}, "commit 5")

    refreshed = collect_file_churn(repo)
    assert refreshed["src/c.py"] == 3
    assert refreshed["src/a.py"] == 3
