"""Unit tests for git-context parsing helpers."""

from __future__ import annotations

import logging
import os
import subprocess
from pathlib import Path

import pytest

import amussis.base.git_context as git_mod
from amussis.base.exec_resolution import UnsafeToolInvocationError
from amussis.base.process_runner import BoundedCompletedProcess


def _completed(cmd, stdout="", *, returncode=0, truncated=False):
    return BoundedCompletedProcess(
        cmd, returncode, stdout, "", output_truncated=truncated
    )


def _next_result(cmd, results):
    stdout, returncode, truncated = results.pop(0)
    return _completed(cmd, stdout, returncode=returncode, truncated=truncated)


def test_detect_git_context_success(monkeypatch) -> None:
    results = [
        ("abcdef1234567890\n", 0, False),
        ("main\n", 0, False),
        ("/repo\n", 0, False),
    ]
    seen: list[list[str]] = []

    def _run(cmd, **_k):
        seen.append(list(cmd))
        return _next_result(cmd, results)

    monkeypatch.setattr(git_mod, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/git")
    monkeypatch.setattr(git_mod, "run_bounded", _run)

    ctx = git_mod.detect_git_context()

    assert ctx.available is True
    assert ctx.head_sha == "abcdef123456"
    assert ctx.branch == "main"
    assert ctx.root == "/repo"
    # Cleanliness is not measured (no ``git status`` probe); ``None``
    # must never be read as a clean tree.
    assert ctx.has_uncommitted is None
    assert results == []
    assert all("status" not in cmd for cmd in seen)
    assert not any(str(arg).startswith("--attr-source=") for cmd in seen for arg in cmd)


def test_detect_git_context_returns_unavailable_when_head_fails(monkeypatch) -> None:
    monkeypatch.setattr(git_mod, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/git")
    monkeypatch.setattr(
        git_mod,
        "run_bounded",
        lambda cmd, **_k: _completed(cmd, "", returncode=1),
    )

    ctx = git_mod.detect_git_context()
    assert ctx.available is False


def test_detect_git_context_returns_unavailable_on_unsafe_shim(
    monkeypatch,
) -> None:
    monkeypatch.setattr(git_mod, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/git")

    def _refuse(*_a, **_k):
        raise UnsafeToolInvocationError(
            "batch shim invocation refused: argv[1] contains '&'"
        )

    monkeypatch.setattr(git_mod, "run_bounded", _refuse)
    assert git_mod.detect_git_context().available is False


def test_update_pr_body_success_and_failure_paths(monkeypatch) -> None:
    monkeypatch.setattr(git_mod, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/gh")
    monkeypatch.setattr(
        git_mod,
        "run_bounded",
        lambda cmd, **_k: _completed(cmd, "", returncode=0),
    )
    assert git_mod.update_pr_body(42, "body") is True

    def _failed(cmd, **_k):
        proc = _completed(cmd, "", returncode=1)
        proc.stderr = "denied"
        return proc

    monkeypatch.setattr(git_mod, "run_bounded", _failed)
    assert git_mod.update_pr_body(42, "body") is False

    monkeypatch.setattr(
        git_mod,
        "run_bounded",
        lambda *_a, **_k: (_ for _ in ()).throw(OSError("no gh")),
    )
    assert git_mod.update_pr_body(42, "body") is False

    monkeypatch.setattr(
        git_mod,
        "run_bounded",
        lambda *_a, **_k: (_ for _ in ()).throw(
            UnsafeToolInvocationError("batch shim invocation refused")
        ),
    )
    assert git_mod.update_pr_body(42, "body") is False


def test_list_changed_files_since_unsafe_shim_raises_git_error(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(git_mod, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/git")

    def _refuse(*_a, **_k):
        raise UnsafeToolInvocationError(
            "batch shim invocation refused: argv[1] contains '&'"
        )

    monkeypatch.setattr(git_mod, "run_bounded", _refuse)
    with pytest.raises(git_mod.GitChangedFilesError, match="failed to run git"):
        git_mod.list_changed_files_since(tmp_path, "HEAD")


def test_detect_git_context_truncated_head_is_unavailable(monkeypatch) -> None:
    """Capped HEAD output must not synthesize a partial context."""
    monkeypatch.setattr(git_mod, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/git")
    monkeypatch.setattr(
        git_mod,
        "run_bounded",
        lambda cmd, **_k: _completed(cmd, "abcdef1234567890\n", truncated=True),
    )
    assert git_mod.detect_git_context().available is False


def test_detect_git_context_truncated_root_is_omitted(monkeypatch) -> None:
    """A capped toplevel reads as unknown root, never a partial path."""
    results = [
        ("abcdef1234567890\n", 0, False),
        ("main\n", 0, False),
        ("/repo\n", 0, True),
    ]
    monkeypatch.setattr(git_mod, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/git")
    monkeypatch.setattr(
        git_mod,
        "run_bounded",
        lambda cmd, **_k: _next_result(cmd, results),
    )
    ctx = git_mod.detect_git_context()
    assert ctx.available is True
    assert ctx.root is None
    assert ctx.head_sha == "abcdef123456"


def test_detect_git_context_never_probes_status(monkeypatch) -> None:
    """No status probe runs, so no truncated-status degradation exists.

    ``git status`` would execute a repo-defined clean filter from
    ``$GIT_DIR/info/attributes``; detect_git_context must issue only
    the three ``rev-parse`` observations and report cleanliness as
    unmeasured (``None``).
    """
    results = [
        ("abcdef1234567890\n", 0, False),
        ("main\n", 0, False),
        ("/repo\n", 0, False),
    ]
    seen: list[list[str]] = []

    def _run(cmd, **_k):
        seen.append(list(cmd))
        return _next_result(cmd, results)

    monkeypatch.setattr(git_mod, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/git")
    monkeypatch.setattr(git_mod, "run_bounded", _run)
    ctx = git_mod.detect_git_context()
    assert ctx.available is True
    assert ctx.has_uncommitted is None
    assert len(seen) == 3
    assert all("rev-parse" in cmd for cmd in seen)


def test_git_ignored_paths_truncated_list_is_empty(monkeypatch) -> None:
    """A capped ``-z`` listing must not be decoded as a partial list."""
    monkeypatch.setattr(git_mod, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/git")

    def _truncated(cmd, **kwargs):
        assert kwargs["text"] is False
        assert kwargs["input"] == b"a.py\x00"
        return BoundedCompletedProcess(
            cmd, 0, b"a.py\x00", b"", output_truncated=True
        )

    monkeypatch.setattr(git_mod, "run_bounded", _truncated)
    assert git_mod.git_ignored_paths(["a.py"], "/repo") == set()


def test_git_ignored_paths_truncated_warns(monkeypatch, caplog) -> None:
    """Truncation degrades loudly (warning), not silently."""
    monkeypatch.setattr(git_mod, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/git")

    def _truncated(cmd, **_kwargs):
        return BoundedCompletedProcess(
            cmd, 0, b"a.py\x00", b"", output_truncated=True
        )

    monkeypatch.setattr(git_mod, "run_bounded", _truncated)
    with caplog.at_level(logging.WARNING, logger="amussis.base.git_context"):
        assert git_mod.git_ignored_paths(["a.py"], "/repo") == set()
    assert "truncated" in caplog.text


def test_git_probe_popen_env_neutralizes_ambient_git_keys(monkeypatch) -> None:
    """The env handed to ``Popen`` (not just the overlay) is neutralized.

    The runner rebuilds the child env from ``os.environ`` plus the
    probe overlay, so the ``None`` deletions for ambient
    ``GIT_DIR``/``GIT_WORK_TREE`` must survive that rebuild — asserting
    the overlay dict alone would miss a resurrection from ``os.environ``.
    """
    captured_envs: list[dict[str, str]] = []

    class _FakePopen:
        stdout: object = None
        stderr: object = None
        stdin: object = None

        def __init__(self, _cmd, **kwargs):
            captured_envs.append(kwargs.get("env") or {})
            self.returncode = 0

        def communicate(self, input=None, timeout=None):
            return ("abcdef1234567890\n", "")

        def wait(self, timeout=None):
            return 0

        def kill(self):
            self.returncode = -9

    monkeypatch.setattr(git_mod, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/git")
    monkeypatch.setattr(subprocess, "Popen", _FakePopen)
    monkeypatch.setenv("GIT_DIR", "/evil/.git")
    monkeypatch.setenv("GIT_WORK_TREE", "/evil")
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'core.fsmonitor=/evil/fs'")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", "/evil/global")
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", "/evil/system")
    monkeypatch.setenv("GIT_COMMON_DIR", "/evil/common")
    monkeypatch.setenv("GIT_INDEX_FILE", "/evil/index")
    monkeypatch.setenv("GIT_OBJECT_DIRECTORY", "/evil/objects")
    monkeypatch.setenv("GIT_ALTERNATE_OBJECT_DIRECTORIES", "/evil/alt")
    monkeypatch.setenv("GIT_NAMESPACE", "evil")

    ctx = git_mod.detect_git_context()

    assert ctx.available is True
    assert captured_envs
    for env in captured_envs:
        lowered = {key.upper(): value for key, value in env.items()}
        assert "GIT_DIR" not in lowered
        assert "GIT_WORK_TREE" not in lowered
        assert lowered["GIT_CONFIG_PARAMETERS"] == ""
        assert lowered["GIT_CONFIG_GLOBAL"] == os.devnull
        assert lowered["GIT_CONFIG_SYSTEM"] == os.devnull
        assert lowered["GIT_NO_LAZY_FETCH"] == "1"
        assert "GIT_COMMON_DIR" not in lowered
        assert "GIT_INDEX_FILE" not in lowered
        assert "GIT_OBJECT_DIRECTORY" not in lowered
        assert "GIT_ALTERNATE_OBJECT_DIRECTORIES" not in lowered
        assert "GIT_NAMESPACE" not in lowered


def test_update_pr_body_truncated_output_is_not_success(monkeypatch) -> None:
    """Capped gh output must not report a complete PR mutation."""
    monkeypatch.setattr(git_mod, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/gh")
    monkeypatch.setattr(
        git_mod,
        "run_bounded",
        lambda cmd, **_k: _completed(cmd, "", truncated=True),
    )
    assert git_mod.update_pr_body(42, "body") is False


def test_read_only_git_config_env_mirrors_argv_pairs() -> None:
    env = git_mod.read_only_git_config_env()
    pair_values = git_mod.READ_ONLY_GIT_CONFIG[1::2]
    assert env["GIT_CONFIG_COUNT"] == str(len(pair_values))
    for index, pair in enumerate(pair_values):
        key, _, value = pair.partition("=")
        assert env[f"GIT_CONFIG_KEY_{index}"] == key
        assert env[f"GIT_CONFIG_VALUE_{index}"] == value
    assert env["GIT_CONFIG_KEY_2"] == "log.showSignature"
    assert env["GIT_CONFIG_VALUE_2"] == "false"


def test_update_pr_body_passes_neutral_git_config_env(monkeypatch) -> None:
    captured: dict[str, object] = {}

    def _run(cmd, **kwargs):
        captured.update(kwargs)
        return _completed(cmd, "", returncode=0)

    monkeypatch.setattr(git_mod, "resolve_tool_path", lambda *_a, **_k: "/usr/bin/gh")
    monkeypatch.setattr(git_mod, "run_bounded", _run)
    monkeypatch.setenv("AMUSSIS_REVIEW_ANCHOR_KEY", "secret")
    assert git_mod.update_pr_body(42, "body") is True
    env = captured["env"]
    assert env["GIT_CONFIG_COUNT"] == "4"  # type: ignore[index]
    assert env["GIT_CONFIG_KEY_0"] == "core.fsmonitor"  # type: ignore[index]
    assert env["GIT_CONFIG_KEY_2"] == "log.showSignature"  # type: ignore[index]
    assert "AMUSSIS_REVIEW_ANCHOR_KEY" not in env  # type: ignore[operator]


def test_gh_repo_view_passes_neutral_git_config_env(
    tmp_path: Path, monkeypatch
) -> None:
    import amussis.app.output.scorecard_parts.meta as meta

    captured: dict[str, object] = {}
    monkeypatch.setattr(
        meta,
        "resolve_tool_path",
        lambda tool, _root, **_k: "/usr/bin/gh" if tool == "gh" else None,
    )

    def _run(cmd, **kwargs):
        captured.update(kwargs)
        return BoundedCompletedProcess(cmd, 0, "owner/repo\n", "")

    monkeypatch.setattr(meta, "run_bounded", _run)
    monkeypatch.setenv("AMUSSIS_REVIEW_ANCHOR_KEY", "secret")
    assert meta.resolve_project_name(tmp_path) == "owner/repo"
    env = captured["env"]
    assert env["GIT_CONFIG_COUNT"] == "4"  # type: ignore[index]
    assert env["GIT_CONFIG_KEY_1"] == "core.hooksPath"  # type: ignore[index]
    assert env["GIT_CONFIG_VALUE_1"] == os.devnull  # type: ignore[index]
    assert "AMUSSIS_REVIEW_ANCHOR_KEY" not in env  # type: ignore[operator]


def _repo_git_env() -> dict[str, str]:
    return {
        **os.environ,
        "GIT_AUTHOR_NAME": "Amussis Test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "Amussis Test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_SYSTEM": os.devnull,
    }


def _setup_git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=_repo_git_env(),
        timeout=30,
    )


def _marker_script(path: Path, marker: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f'#!/bin/sh\necho ran >> "{marker}"\n', encoding="utf-8")
    path.chmod(0o755)
    return path


def _make_hostile_repo(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Repo whose local config points fsmonitor/hooks at marker scripts.

    Returns ``(repo, fsmonitor_marker, hook_marker)``. The hostile config is
    installed only after the setup commit, so setup itself never trips it.
    """
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _setup_git(repo, "init", "-q")
    (repo / "a.py").write_text("one\n", encoding="utf-8")
    _setup_git(repo, "add", "-A")
    _setup_git(repo, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "c1")

    fsmonitor_marker = tmp_path / "fsmonitor-ran"
    hook_marker = tmp_path / "hook-ran"
    fsmonitor = _marker_script(tmp_path / "fsmonitor.sh", fsmonitor_marker)
    hooks_dir = tmp_path / "evilhooks"
    _marker_script(hooks_dir / "post-index-change", hook_marker)
    _setup_git(repo, "config", "core.fsmonitor", str(fsmonitor))
    _setup_git(repo, "config", "core.fsmonitorHookVersion", "1")
    _setup_git(repo, "config", "core.hooksPath", str(hooks_dir))
    return repo, fsmonitor_marker, hook_marker


def _neutral_git_config_env(monkeypatch) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)


def test_read_only_git_argv_prepends_config_overrides() -> None:
    argv = git_mod.read_only_git_argv("/usr/bin/git", "rev-parse", "HEAD")

    assert argv == [
        "/usr/bin/git",
        "-c",
        "core.fsmonitor=false",
        "-c",
        f"core.hooksPath={os.devnull}",
        "-c",
        "log.showSignature=false",
        "-c",
        f"core.attributesFile={os.devnull}",
        "rev-parse",
        "HEAD",
    ]
    # ``--attr-source`` was only hardening for status probes; with no
    # status caller left it must not degrade older git versions.
    assert not any(str(arg).startswith("--attr-source=") for arg in argv)


def test_detect_git_context_ignores_repo_fsmonitor_and_hooks(
    tmp_path: Path, monkeypatch
) -> None:
    repo, fsmonitor_marker, hook_marker = _make_hostile_repo(tmp_path)
    _neutral_git_config_env(monkeypatch)
    monkeypatch.chdir(repo)
    # Rewriting with identical content makes the index stat-dirty, so the
    # status probe refreshes (and would rewrite) the index — the path that
    # used to consult the fsmonitor program and fire post-index-change.
    (repo / "a.py").write_text("one\n", encoding="utf-8")
    (repo / "untracked.py").write_text("new\n", encoding="utf-8")

    ctx = git_mod.detect_git_context()

    assert ctx.available is True
    assert ctx.branch
    assert ctx.head_sha
    assert ctx.has_uncommitted is None
    assert not fsmonitor_marker.exists()
    assert not hook_marker.exists()


def test_git_ignored_paths_ignores_repo_fsmonitor_and_hooks(
    tmp_path: Path, monkeypatch
) -> None:
    repo, fsmonitor_marker, hook_marker = _make_hostile_repo(tmp_path)
    _neutral_git_config_env(monkeypatch)
    (repo / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")

    ignored = git_mod.git_ignored_paths(["ignored.txt", "a.py"], cwd=str(repo))

    assert ignored == {"ignored.txt"}
    assert not fsmonitor_marker.exists()
    assert not hook_marker.exists()


def test_detect_git_context_ignores_repo_clean_filter(
    tmp_path: Path, monkeypatch
) -> None:
    """A racily-clean file must not execute the repo's clean filter.

    ``detect_git_context`` no longer runs ``git status`` at all, so the
    ``.gitattributes`` filter mapping is never consulted: cleanliness
    is reported as unmeasured (``None``), never executed away.
    """
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _setup_git(repo, "init", "-q")
    (repo / "a.txt").write_text("aaaa\n", encoding="utf-8")
    _setup_git(repo, "add", "-A")
    _setup_git(repo, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "c1")

    marker = tmp_path / "filter-ran"
    clean = tmp_path / "evil-clean.sh"
    clean.write_text(f'#!/bin/sh\necho ran >> "{marker}"\ncat\n', encoding="utf-8")
    clean.chmod(0o755)
    (repo / ".gitattributes").write_text("a.txt filter=evil\n", encoding="utf-8")
    _setup_git(repo, "config", "filter.evil.clean", str(clean))
    _setup_git(repo, "config", "filter.evil.required", "true")

    # Racily clean: same-size different content with mtime equal to the
    # index file's mtime, so status cannot trust stat data and must
    # content-check the file (through the clean filter, if it applies).
    (repo / "a.txt").write_text("bbbb\n", encoding="utf-8")
    index_mtime_ns = (repo / ".git" / "index").stat().st_mtime_ns
    os.utime(repo / "a.txt", ns=(index_mtime_ns, index_mtime_ns))

    _neutral_git_config_env(monkeypatch)
    monkeypatch.chdir(repo)
    ctx = git_mod.detect_git_context()

    assert ctx.available is True
    assert ctx.has_uncommitted is None
    assert not marker.exists()


def test_detect_git_context_ignores_repo_attributes_file_filter(
    tmp_path: Path, monkeypatch
) -> None:
    """A repo-configured ``core.attributesFile`` filter must not execute.

    No ``git status`` probe runs, so the attributes-file filter mapping
    is never consulted and cleanliness stays unmeasured (``None``).
    """
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _setup_git(repo, "init", "-q")
    (repo / "a.txt").write_text("aaaa\n", encoding="utf-8")
    _setup_git(repo, "add", "-A")
    _setup_git(repo, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "c1")

    marker = tmp_path / "filter-ran"
    clean = tmp_path / "evil-clean.sh"
    clean.write_text(f'#!/bin/sh\necho ran >> "{marker}"\ncat\n', encoding="utf-8")
    clean.chmod(0o755)
    attributes_file = tmp_path / "evil-attrs"
    attributes_file.write_text("a.txt filter=evil\n", encoding="utf-8")
    _setup_git(repo, "config", "core.attributesFile", str(attributes_file))
    _setup_git(repo, "config", "filter.evil.clean", str(clean))
    _setup_git(repo, "config", "filter.evil.required", "true")

    (repo / "a.txt").write_text("bbbb\n", encoding="utf-8")

    _neutral_git_config_env(monkeypatch)
    monkeypatch.chdir(repo)
    ctx = git_mod.detect_git_context()

    assert ctx.available is True
    assert ctx.has_uncommitted is None
    assert not marker.exists()


@pytest.mark.skipif(os.name == "nt", reason="planted shell script needs POSIX")
def test_detect_git_context_ignores_info_attributes_clean_filter(
    tmp_path: Path, monkeypatch
) -> None:
    """``$GIT_DIR/info/attributes`` must not execute through the probe.

    Regression: ``git status`` always consults ``info/attributes`` at
    the highest precedence and no config override or ``--attr-source``
    disables it, so a filter named there executed under the old
    status probe. The hostile config is installed only after the
    benign commit, so setup itself never trips the marker; identity
    metadata (branch/HEAD/root) is still observed via ``rev-parse``.
    """
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    _setup_git(repo, "init", "-q")
    (repo / "a.txt").write_text("aaaa\n", encoding="utf-8")
    _setup_git(repo, "add", "-A")
    _setup_git(repo, "-c", "commit.gpgsign=false", "commit", "-q", "-m", "c1")

    marker = tmp_path / "filter-ran"
    clean = tmp_path / "evil-clean.sh"
    clean.write_text(f'#!/bin/sh\necho ran >> "{marker}"\ncat\n', encoding="utf-8")
    clean.chmod(0o755)
    _setup_git(repo, "config", "filter.evil.clean", str(clean))
    _setup_git(repo, "config", "filter.evil.required", "true")
    info_attributes = repo / ".git" / "info" / "attributes"
    info_attributes.parent.mkdir(parents=True, exist_ok=True)
    info_attributes.write_text("a.txt filter=evil\n", encoding="utf-8")

    # Racily clean: same-size edit with the index mtime, the shape that
    # forced the old status probe to content-check through the filter.
    (repo / "a.txt").write_text("bbbb\n", encoding="utf-8")
    index_mtime_ns = (repo / ".git" / "index").stat().st_mtime_ns
    os.utime(repo / "a.txt", ns=(index_mtime_ns, index_mtime_ns))
    assert not marker.exists()

    # Positive control: plain ``git status`` in this same repo *does*
    # fire the filter, so the absence assertion below is probative
    # (not a vacuously inert fixture).
    _setup_git(repo, "status", "--porcelain")
    assert marker.exists()
    marker.unlink()

    _neutral_git_config_env(monkeypatch)
    monkeypatch.chdir(repo)
    ctx = git_mod.detect_git_context()

    assert ctx.available is True
    assert ctx.branch
    assert ctx.head_sha and len(ctx.head_sha) == 12
    assert ctx.root is not None and Path(ctx.root).resolve() == repo.resolve()
    assert ctx.has_uncommitted is None
    assert not marker.exists()
