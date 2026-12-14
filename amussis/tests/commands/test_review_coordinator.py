"""Tests for review coordinator baseline helpers."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from amussis.intelligence.review import coordinator as mod


def _resolve_git(monkeypatch, value: str | None = "/usr/bin/git") -> None:
    monkeypatch.setattr(mod, "resolve_tool_path", lambda *_a, **_k: value)


def test_git_baseline_returns_none_tuple_when_status_raises_oserror(
    monkeypatch,
) -> None:
    _resolve_git(monkeypatch)
    calls: list[list[str]] = []

    def _run(command, **_kwargs):
        calls.append(command)
        if command[-2:] == ["rev-parse", "HEAD"]:
            return SimpleNamespace(returncode=0, stdout="abc123\n")
        raise OSError("git unavailable")

    assert mod.git_baseline(Path("/tmp/project"), subprocess_run=_run) == (None, None)
    assert len(calls) == 2


def test_git_baseline_hashes_status_output_when_both_commands_succeed(
    monkeypatch,
) -> None:
    _resolve_git(monkeypatch)

    def _run(command, **_kwargs):
        if command[-2:] == ["rev-parse", "HEAD"]:
            return SimpleNamespace(returncode=0, stdout="abc123\n")
        return SimpleNamespace(returncode=0, stdout=" M foo.py\n?? bar.py\n")

    head, status_hash = mod.git_baseline(Path("/tmp/project"), subprocess_run=_run)

    assert head == "abc123"
    assert status_hash == mod._stable_json_sha256(" M foo.py\n?? bar.py\n")


def test_git_baseline_passes_timeout_and_scrubbed_env(
    monkeypatch, tmp_path: Path
) -> None:
    _resolve_git(monkeypatch)
    monkeypatch.setenv("AMUSSIS_REVIEW_ANCHOR_KEY", "secret")
    captured: dict = {}

    def _run(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        if command[-2:] == ["rev-parse", "HEAD"]:
            return SimpleNamespace(returncode=0, stdout="abc123\n")
        return SimpleNamespace(returncode=0, stdout="")

    head, _hash = mod.git_baseline(tmp_path, subprocess_run=_run)

    assert head == "abc123"
    command = captured["command"]
    assert command[0] == "/usr/bin/git"
    assert command[1:3] == ["-C", str(tmp_path)]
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
