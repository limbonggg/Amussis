"""Tests for review coordinator baseline helpers."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis.base.exec_resolution import UnsafeToolInvocationError
from amussis.intelligence.review import coordinator as mod


def _resolve_git(monkeypatch, value: str | None = "/usr/bin/git") -> None:
    monkeypatch.setattr(mod, "resolve_tool_path", lambda *_a, **_k: value)


def test_git_baseline_returns_none_tuple_when_head_raises_oserror(
    monkeypatch,
) -> None:
    _resolve_git(monkeypatch)
    calls: list[list[str]] = []

    def _run(command, **_kwargs):
        calls.append(command)
        raise OSError("git unavailable")

    assert mod.git_baseline(Path("/tmp/project"), subprocess_run=_run) == (None, None)
    assert len(calls) == 1


def test_git_baseline_unsafe_shim_degrades_to_none_tuple(monkeypatch) -> None:
    _resolve_git(monkeypatch)

    def _run(command, **_kwargs):
        raise UnsafeToolInvocationError(
            "batch shim invocation refused: argv[1] contains '&'"
        )

    assert mod.git_baseline(Path("/tmp/project"), subprocess_run=_run) == (None, None)


def test_git_baseline_returns_head_with_unmeasured_status(
    monkeypatch,
) -> None:
    """Status is not measured: HEAD only, ``None`` hash, no status call.

    Hashing (empty or otherwise) status text would fabricate a
    clean/dirty baseline and runs ``git status``, which can execute a
    repo filter from ``$GIT_DIR/info/attributes``.
    """
    _resolve_git(monkeypatch)
    calls: list[list[str]] = []

    def _run(command, **_kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout="abc123\n")

    result = mod.git_baseline(Path("/tmp/project"), subprocess_run=_run)

    assert result == ("abc123", None)
    assert len(calls) == 1
    assert calls[0][-2:] == ["rev-parse", "HEAD"]
    assert "status" not in calls[0]


def test_git_baseline_passes_timeout_and_scrubbed_env(
    monkeypatch, tmp_path: Path
) -> None:
    _resolve_git(monkeypatch)
    monkeypatch.setenv("AMUSSIS_REVIEW_ANCHOR_KEY", "secret")
    captured: dict = {}

    def _run(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return SimpleNamespace(returncode=0, stdout="abc123\n")

    head, status_hash = mod.git_baseline(tmp_path, subprocess_run=_run)

    assert head == "abc123"
    assert status_hash is None
    command = captured["command"]
    assert command[0] == "/usr/bin/git"
    assert "core.fsmonitor=false" in command
    assert "log.showSignature=false" in command
    assert not any(str(arg).startswith("--attr-source=") for arg in command)
    assert command[command.index("-C") + 1] == str(tmp_path)
    kwargs = captured["kwargs"]
    assert kwargs["timeout"] == 5
    assert kwargs["capture_output"] is True
    assert kwargs["text"] is True
    assert "AMUSSIS_REVIEW_ANCHOR_KEY" not in kwargs["env"]


def test_runner_timeout_degrades_to_none_tuple(monkeypatch) -> None:
    _resolve_git(monkeypatch)

    def _run(command, **_kwargs):
        raise subprocess.TimeoutExpired(command, 5)

    assert mod.git_baseline(Path("/tmp/project"), subprocess_run=_run) == (None, None)


def test_truncated_head_output_degrades_to_none_tuple(monkeypatch) -> None:
    _resolve_git(monkeypatch)
    calls: list = []

    def _run(command, **_kwargs):
        calls.append(command)
        return SimpleNamespace(
            returncode=0, stdout="abc123\n", output_truncated=True
        )

    assert mod.git_baseline(Path("/tmp/project"), subprocess_run=_run) == (None, None)
    assert len(calls) == 1


def test_missing_git_returns_none_without_invoking_runner(monkeypatch) -> None:
    _resolve_git(monkeypatch, None)
    calls: list = []

    def _run(command, **_kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout="abc123\n")

    assert mod.git_baseline(Path("/tmp/project"), subprocess_run=_run) == (None, None)
    assert calls == []


@pytest.mark.skipif(os.name == "nt", reason="planted shell script needs POSIX")
def test_repo_local_git_is_never_executed(
    monkeypatch, tmp_path: Path
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    marker = tmp_path / "hijacked"
    planted = repo / "git"
    planted.write_text(
        f"#!/bin/sh\necho hijacked > {marker}\necho deadbeef\n"
    )
    planted.chmod(0o755)
    monkeypatch.setenv("PATH", str(repo))
    monkeypatch.chdir(repo)

    assert mod.git_baseline(repo) == (None, None)
    assert not marker.exists(), "the repository's git binary was executed"


@pytest.mark.skipif(os.name == "nt", reason="planted shell script needs POSIX")
def test_git_baseline_ignores_repo_fsmonitor_config(
    monkeypatch, tmp_path: Path
) -> None:
    """Repo-local ``core.fsmonitor`` must not execute under the HEAD probe."""
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Amussis Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Amussis Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
    }

    def _git(*args: str) -> None:
        subprocess.run(
            ["git", "-C", str(repo), *args],
            check=True,
            capture_output=True,
            env=env,
            timeout=30,
        )

    _git("init", "-q")
    (repo / "a.py").write_text("one\n", encoding="utf-8")
    _git("add", "-A")
    _git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "c1")

    marker = tmp_path / "fsmonitor-ran"
    fsmonitor = tmp_path / "evil-fsmonitor.sh"
    fsmonitor.write_text(f'#!/bin/sh\necho ran >> "{marker}"\n', encoding="utf-8")
    fsmonitor.chmod(0o755)
    _git("config", "core.fsmonitor", str(fsmonitor))
    _git("config", "core.fsmonitorHookVersion", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)

    head, status_hash = mod.git_baseline(repo)

    assert head is not None and len(head) == 40
    assert status_hash is None
    assert not marker.exists()


def _drift_run(head: str):
    calls: list[list[str]] = []

    def _run(command, **_kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout=f"{head}\n")

    _run.calls = calls  # type: ignore[attr-defined]
    return _run


def test_git_drift_skips_when_expected_git_values_are_none(
    monkeypatch, tmp_path: Path
) -> None:
    """Both-``None`` expected baseline is unknown, never ``"None"``."""
    _resolve_git(monkeypatch)
    run = _drift_run("abc123")

    reasons = mod._git_drift_reasons(
        {"git_head": None, "git_status_sha256": None},
        project_root=tmp_path,
        subprocess_run=run,
    )

    assert reasons == []
    assert run.calls == []


def test_git_drift_treats_unmeasured_status_as_unknown(
    monkeypatch, tmp_path: Path
) -> None:
    """A stored status hash vs unmeasured (``None``) observed: no drift."""
    _resolve_git(monkeypatch)
    run = _drift_run("abc123")

    reasons = mod._git_drift_reasons(
        {"git_head": "abc123", "git_status_sha256": "deadbeef"},
        project_root=tmp_path,
        subprocess_run=run,
    )

    assert reasons == []


def test_git_drift_still_flags_head_change_with_unknown_status(
    monkeypatch, tmp_path: Path
) -> None:
    _resolve_git(monkeypatch)
    run = _drift_run("newhead")

    reasons = mod._git_drift_reasons(
        {"git_head": "oldhead", "git_status_sha256": None},
        project_root=tmp_path,
        subprocess_run=run,
    )

    assert reasons == ["git HEAD changed"]


@pytest.mark.skipif(os.name == "nt", reason="planted shell script needs POSIX")
def test_git_baseline_ignores_info_attributes_clean_filter(
    monkeypatch, tmp_path: Path
) -> None:
    """``$GIT_DIR/info/attributes`` filter must not run via git_baseline.

    The hostile config is installed only after the benign commit; the
    baseline then returns the real HEAD with unmeasured (``None``)
    status and never executes the repo-defined filter.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Amussis Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Amussis Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
    }

    def _git(*args: str) -> None:
        subprocess.run(
            ["git", "-C", str(repo), *args],
            check=True,
            capture_output=True,
            env=env,
            timeout=30,
        )

    _git("init", "-q")
    (repo / "a.txt").write_text("aaaa\n", encoding="utf-8")
    _git("add", "-A")
    _git("-c", "commit.gpgsign=false", "commit", "-q", "-m", "c1")

    marker = tmp_path / "filter-ran"
    clean = tmp_path / "evil-clean.sh"
    clean.write_text(f'#!/bin/sh\necho ran >> "{marker}"\ncat\n', encoding="utf-8")
    clean.chmod(0o755)
    _git("config", "filter.evil.clean", str(clean))
    _git("config", "filter.evil.required", "true")
    info_attributes = repo / ".git" / "info" / "attributes"
    info_attributes.parent.mkdir(parents=True, exist_ok=True)
    info_attributes.write_text("a.txt filter=evil\n", encoding="utf-8")

    (repo / "a.txt").write_text("bbbb\n", encoding="utf-8")
    ns = (repo / ".git" / "index").stat().st_mtime_ns
    os.utime(repo / "a.txt", ns=(ns, ns))
    assert not marker.exists()

    # Positive control: plain ``git status`` fires the filter here.
    _git("status", "--porcelain")
    assert marker.exists()
    marker.unlink()

    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)

    head, status_hash = mod.git_baseline(repo)

    assert head is not None and len(head) == 40
    assert status_hash is None
    assert not marker.exists()
