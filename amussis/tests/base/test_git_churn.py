"""Tests for git churn collection (amussis.base.git_churn)."""

from __future__ import annotations

import logging
import os
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

from amussis.base.exec_resolution import UnsafeToolInvocationError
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
    host load, so the TimeoutExpired raise is simulated at the bounded runner.
    """
    repo = _make_churn_repo(tmp_path)

    def _boom(*args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=["git"], timeout=0.001)

    monkeypatch.setattr("amussis.base.git_churn.run_bounded", _boom)

    assert collect_file_churn(repo, timeout_s=0.001) == {}


def test_collect_file_churn_unsafe_shim_degrades_to_empty(tmp_path, monkeypatch):
    """An unsafe batch shim is a tool failure, not an escaping exception."""
    repo = _make_churn_repo(tmp_path)

    def _refuse(*args, **kwargs):
        raise UnsafeToolInvocationError(
            "batch shim invocation refused: argv[1] contains '&'"
        )

    monkeypatch.setattr("amussis.base.git_churn.run_bounded", _refuse)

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


def test_collect_file_churn_ignores_repo_fsmonitor_and_hooks_config(
    tmp_path, monkeypatch
):
    """Hostile repo-local executable config must not run, data still returns."""
    repo = _make_churn_repo(tmp_path)
    fsmonitor_marker = tmp_path / "fsmonitor-ran"
    hook_marker = tmp_path / "hook-ran"
    fsmonitor = tmp_path / "fsmonitor.sh"
    fsmonitor.write_text(
        f'#!/bin/sh\necho ran >> "{fsmonitor_marker}"\n', encoding="utf-8"
    )
    fsmonitor.chmod(0o755)
    hooks_dir = tmp_path / "evilhooks"
    hooks_dir.mkdir()
    hook = hooks_dir / "post-index-change"
    hook.write_text(f'#!/bin/sh\necho ran >> "{hook_marker}"\n', encoding="utf-8")
    hook.chmod(0o755)
    _run_git(repo, "config", "core.fsmonitor", str(fsmonitor))
    _run_git(repo, "config", "core.fsmonitorHookVersion", "1")
    _run_git(repo, "config", "core.hooksPath", str(hooks_dir))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)

    churn = collect_file_churn(repo)

    assert churn == {"src/a.py": 3, "src/b.py": 2, "src/c.py": 1}
    assert not fsmonitor_marker.exists()
    assert not hook_marker.exists()


def test_collect_file_churn_passes_read_only_config_overrides(tmp_path, monkeypatch):
    """Every churn subprocess argv carries the read-only config seam."""
    repo = _make_churn_repo(tmp_path)
    seen: list[str] = []
    from amussis.base.process_runner import run_bounded as real_run_bounded

    def capturing_run(argv, **kwargs):
        seen.append(argv if isinstance(argv, str) else " ".join(argv))
        return real_run_bounded(argv, **kwargs)

    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    monkeypatch.setattr("amussis.base.git_churn.run_bounded", capturing_run)

    assert collect_file_churn(repo) == {"src/a.py": 3, "src/b.py": 2, "src/c.py": 1}
    assert seen
    for argv in seen:
        assert "core.fsmonitor=false" in argv
        assert f"core.hooksPath={os.devnull}" in argv
        assert "log.showSignature=false" in argv
        assert f"core.attributesFile={os.devnull}" in argv
        assert not any(str(arg).startswith("--attr-source=") for arg in argv.split())


def test_collect_file_churn_ignores_repo_signature_verification_config(
    tmp_path, monkeypatch
):
    """A crafted gpgsig HEAD plus showSignature config must not run gpg.

    The signed commit is built with plumbing (``hash-object``) so the test
    needs no real key; it reuses the parent tree, so churn counts are
    unchanged. Its timestamp is now so the ``--since`` window includes it.
    """
    repo = _make_churn_repo(tmp_path)
    tree = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD^{tree}"],
        check=True,
        capture_output=True,
        text=True,
        env=_git_env(),
        timeout=30,
    ).stdout.strip()
    parent = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
        env=_git_env(),
        timeout=30,
    ).stdout.strip()
    stamp = int(datetime.now().astimezone().timestamp())
    sig_lines = [
        "-----BEGIN PGP SIGNATURE-----",
        "",
        "fake-signature-bytes",
        "-----END PGP SIGNATURE-----",
    ]
    # gpgsig continuation lines carry one leading space.
    content = (
        f"tree {tree}\n"
        f"parent {parent}\n"
        f"author Amussis Test <test@example.invalid> {stamp} +0000\n"
        f"committer Amussis Test <test@example.invalid> {stamp} +0000\n"
        "gpgsig -----BEGIN PGP SIGNATURE-----\n"
        + "".join(
            f" {line}\n" if line else " \n" for line in sig_lines[1:]
        )
        + "\nsigned head\n"
    )
    signed = subprocess.run(
        ["git", "-C", str(repo), "hash-object", "-t", "commit", "-w", "--stdin"],
        check=True,
        capture_output=True,
        env=_git_env(),
        timeout=30,
        input=content.encode("utf-8"),
    ).stdout.decode("ascii").strip()
    _run_git(repo, "update-ref", "HEAD", signed)

    marker = tmp_path / "gpg-ran"
    evil_gpg = tmp_path / "evil-gpg.sh"
    evil_gpg.write_text(f'#!/bin/sh\necho ran >> "{marker}"\n', encoding="utf-8")
    evil_gpg.chmod(0o755)
    _run_git(repo, "config", "log.showSignature", "true")
    _run_git(repo, "config", "gpg.program", str(evil_gpg))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)

    churn = collect_file_churn(repo)

    assert churn == {"src/a.py": 3, "src/b.py": 2, "src/c.py": 1}
    assert not marker.exists()


def test_collect_file_churn_truncated_log_counts_nothing(tmp_path, monkeypatch):
    """Capped ``git log`` output must not count a partial entry list."""
    import amussis.base.git_churn as churn_mod
    from amussis.base.process_runner import BoundedCompletedProcess

    repo = _make_churn_repo(tmp_path)
    monkeypatch.setattr(churn_mod, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/git")

    def _fake_run_bounded(cmd, **_kwargs):
        if "log" in cmd:
            return BoundedCompletedProcess(
                cmd, 0, "src/a.py\n", "", output_truncated=True
            )
        return BoundedCompletedProcess(cmd, 0, "abc123\n", "")

    monkeypatch.setattr(churn_mod, "run_bounded", _fake_run_bounded)
    assert collect_file_churn(repo) == {}


def test_collect_file_churn_truncated_log_warns(tmp_path, monkeypatch, caplog):
    """Truncation degrades loudly (warning), not at debug only."""
    import amussis.base.git_churn as churn_mod
    from amussis.base.process_runner import BoundedCompletedProcess

    repo = _make_churn_repo(tmp_path)
    monkeypatch.setattr(churn_mod, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/git")

    def _fake_run_bounded(cmd, **_kwargs):
        if "log" in cmd:
            return BoundedCompletedProcess(
                cmd, 0, "src/a.py\n", "", output_truncated=True
            )
        return BoundedCompletedProcess(cmd, 0, "abc123\n", "")

    monkeypatch.setattr(churn_mod, "run_bounded", _fake_run_bounded)
    with caplog.at_level(logging.WARNING, logger="amussis.base.git_churn"):
        assert collect_file_churn(repo) == {}
    assert "truncated" in caplog.text


def test_collect_file_churn_passes_neutral_git_env_overlay(
    tmp_path, monkeypatch
):
    """Ambient git placement/config keys never reach churn probes.

    The overlay handed to ``run_bounded`` carries the neutralization
    (``None`` deletion sentinel for ``GIT_DIR``/``GIT_WORK_TREE``);
    the runner applies it when building the Popen env (pinned at the
    Popen layer in the git-context tests).
    """
    import amussis.base.git_churn as churn_mod

    real_run_bounded = churn_mod.run_bounded
    seen_envs: list[object] = []

    def capturing_run(argv, **kwargs):
        seen_envs.append(kwargs.get("env"))
        return real_run_bounded(argv, **kwargs)

    repo = _make_churn_repo(tmp_path)
    monkeypatch.setenv("GIT_DIR", "/evil/.git")
    monkeypatch.setenv("GIT_WORK_TREE", "/evil")
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'core.fsmonitor=/evil/fs'")
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/evil/system")
    monkeypatch.setattr("amussis.base.git_churn.run_bounded", capturing_run)

    assert collect_file_churn(repo) == {"src/a.py": 3, "src/b.py": 2, "src/c.py": 1}
    assert seen_envs
    for env in seen_envs:
        assert env["GIT_DIR"] is None
        assert env["GIT_WORK_TREE"] is None
        assert env["GIT_CONFIG_PARAMETERS"] == ""
        assert env["GIT_CONFIG_GLOBAL"] == os.devnull
        assert env["GIT_CONFIG_SYSTEM"] == os.devnull
        assert env["GIT_NO_LAZY_FETCH"] == "1"
