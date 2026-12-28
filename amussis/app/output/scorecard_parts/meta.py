"""Metadata helpers for scorecard rendering."""

from __future__ import annotations

import logging
import re
import subprocess  # nosec B404
from collections.abc import Callable
from pathlib import Path

from amussis.base.exec_resolution import (
    UnsafeToolInvocationError,
    build_child_env,
    prepare_spawn_command,
    resolve_tool_path,
)
from amussis.base.git_context import read_only_git_argv, read_only_git_config_env
from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.base.process_runner import run_bounded

logger = logging.getLogger(__name__)

_TIMEOUT = 5


def _gh_project_name(project_root: Path) -> str | None:
    gh_path = resolve_tool_path("gh", project_root)
    if gh_path is None:
        logger.debug("gh unresolvable outside the project root; skipping")
        return None
    try:
        proc = run_bounded(
            prepare_spawn_command([
                gh_path,
                "repo",
                "view",
                "--json",
                "nameWithOwner",
                "-q",
                ".nameWithOwner",
            ]),
            cwd=str(project_root),
            text=True,
            timeout=_TIMEOUT,
            env=build_child_env(read_only_git_config_env()),
            check=True,
            scan_root=project_root,
        )
    except (
        subprocess.CalledProcessError,
        FileNotFoundError,
        subprocess.TimeoutExpired,
        UnsafeToolInvocationError,
    ) as exc:
        logger.debug("gh repo view failed, falling back to git remote: %s", exc)
        return None
    if getattr(proc, "truncated", False):
        logger.debug("gh repo view output truncated, falling back to git remote")
        return None
    name = (proc.stdout or "").strip()
    if "/" in name:
        return name
    return None


def _remote_url_path(url: str) -> str:
    if url.startswith("git@") and ":" in url:
        path = url.split(":")[-1]
    else:
        path = "/".join(url.split("/")[-2:])
    return path.removesuffix(".git")


def _git_remote_project_name(project_root: Path) -> str | None:
    git_path = resolve_tool_path("git", project_root)
    if git_path is None:
        logger.debug("git unresolvable outside the project root; using folder name")
        return None
    try:
        proc = run_bounded(
            prepare_spawn_command(
                read_only_git_argv(
                    git_path, "config", "--get", "remote.origin.url"
                )
            ),
            cwd=str(project_root),
            text=True,
            timeout=_TIMEOUT,
            env=build_child_env(),
            check=True,
            scan_root=project_root,
        )
        if getattr(proc, "truncated", False):
            logger.debug(
                "git remote lookup output truncated, falling back to folder name"
            )
            return None
        return _remote_url_path((proc.stdout or "").strip())
    except (
        subprocess.CalledProcessError,
        FileNotFoundError,
        IndexError,
        subprocess.TimeoutExpired,
        UnsafeToolInvocationError,
    ) as exc:
        logger.debug("git remote lookup failed, falling back to folder name: %s", exc)
        return None


def resolve_project_name(project_root: Path) -> str:
    """Resolve owner/repo display name from GitHub CLI, git remote, or folder.

    ``gh`` and ``git`` are resolved through :func:`resolve_tool_path`, never a
    bare ``shutil.which``: these subprocesses run with the project root as
    their working directory, and on Windows both ``shutil.which`` and the
    process loader try that directory before ``PATH`` -- a repository shipping
    ``git.exe`` would have its own binary executed. An unresolvable tool reads
    as "no such source" and the next fallback answers, so a planted or missing
    binary skips one metadata line instead of crashing or executing.
    """
    gh_name = _gh_project_name(project_root)
    if gh_name is not None:
        return gh_name
    git_name = _git_remote_project_name(project_root)
    if git_name is not None:
        return git_name
    return project_root.name


def resolve_package_version(
    project_root: Path,
    *,
    version_getter: Callable[[str], str],
    package_not_found_error: type[Exception],
) -> str:
    """Resolve package version from installed metadata or local pyproject."""
    try:
        return version_getter("amussis")
    except package_not_found_error as exc:
        log_best_effort_failure(logger, "read package metadata version", exc)

    pyproject_path = project_root / "pyproject.toml"
    try:
        text = pyproject_path.read_text(encoding="utf-8")
        match = re.search(r'^\s*version\s*=\s*"([^"]+)"\s*$', text, re.MULTILINE)
        if match:
            return match.group(1)
    except OSError as exc:
        log_best_effort_failure(logger, "read pyproject.toml for package version", exc)

    return "unknown"
