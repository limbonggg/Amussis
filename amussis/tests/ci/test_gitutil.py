"""Tests for ``.github/scripts/_gitutil.py`` — the stdlib-only CI git plumbing.

The module is deliberately outside the ``amussis`` package (the workflow
steps that run it install nothing), so it is loaded by file path, the same
way ``scan_blobs`` tests load the gate script.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from amussis.tests.ci._script_loader import load_script_module

REPO_ROOT = Path(__file__).resolve().parents[3]
GITUTIL = REPO_ROOT / ".github" / "scripts" / "_gitutil.py"


@pytest.fixture()
def gitutil():
    return load_script_module("ci_gitutil", GITUTIL)


def test_git_invokes_the_resolved_absolute_executable(gitutil, tmp_path, monkeypatch):
    fake_git = str(tmp_path / "git")
    monkeypatch.setattr(gitutil, "_GIT", fake_git)
    calls = []

    def run(argv, **options):
        calls.append((argv, options))
        return subprocess.CompletedProcess(argv, 0, stdout=b"ok\n", stderr=b"")

    monkeypatch.setattr(gitutil.subprocess, "run", run)
    assert gitutil.git(tmp_path, "rev-parse", "--show-toplevel") == b"ok\n"
    argv, options = calls[0]
    assert argv == [fake_git, "rev-parse", "--show-toplevel"]
    assert options["cwd"] == tmp_path


def test_git_refuses_to_spawn_when_the_executable_is_unresolved(
    gitutil, tmp_path, monkeypatch
):
    monkeypatch.setattr(gitutil, "_GIT", None)

    def run(argv, **options):
        raise AssertionError("no process may spawn without a resolved git")

    monkeypatch.setattr(gitutil.subprocess, "run", run)
    with pytest.raises(gitutil.GitError):
        gitutil.git(tmp_path, "status")


def test_read_blobs_invokes_the_resolved_absolute_executable(
    gitutil, tmp_path, monkeypatch
):
    fake_git = str(tmp_path / "git")
    monkeypatch.setattr(gitutil, "_GIT", fake_git)
    calls = []
    batch = b"deadbeef blob 3\nabc\n"

    def run(argv, **options):
        calls.append((argv, options))
        return subprocess.CompletedProcess(argv, 0, stdout=batch, stderr=b"")

    monkeypatch.setattr(gitutil.subprocess, "run", run)
    assert gitutil.read_blobs(tmp_path, ["HEAD:a"]) == [b"abc"]
    argv, options = calls[0]
    assert argv[:2] == [fake_git, "cat-file"]
    assert options["cwd"] == tmp_path


def test_git_refuses_a_relative_resolution(gitutil, tmp_path, monkeypatch):
    """A relative PATH hit is the partial-path hazard, not a valid resolution."""
    monkeypatch.setattr(gitutil, "_GIT", "git")

    def run(argv, **options):
        raise AssertionError("no process may spawn for a relative git path")

    monkeypatch.setattr(gitutil.subprocess, "run", run)
    with pytest.raises(gitutil.GitError):
        gitutil.git(tmp_path, "status")
