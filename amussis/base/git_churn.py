"""Per-file git churn collection with graceful degradation."""

from __future__ import annotations

import logging
import subprocess  # nosec B404
from pathlib import Path

from amussis.base.exec_resolution import (
    UnsafeToolInvocationError,
    prepare_spawn_command,
    resolve_tool_path,
)
from amussis.base.git_context import read_only_git_argv, read_only_git_env
from amussis.base.process_runner import run_bounded

logger = logging.getLogger(__name__)

_churn_cache: dict[tuple[str, str, int], tuple[dict[str, int], str]] = {}


def _run_git_at(
    root: Path, *, timeout_s: float, args: tuple[str, ...]
) -> subprocess.CompletedProcess[str] | None:
    git_path = resolve_tool_path("git", root)
    if not git_path:
        return None
    try:
        return run_bounded(
            prepare_spawn_command(read_only_git_argv(git_path, "-C", str(root), *args)),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            env=read_only_git_env(),
            scan_root=root,
        )
    except (
        FileNotFoundError,
        subprocess.TimeoutExpired,
        OSError,
        UnsafeToolInvocationError,
    ) as exc:
        logger.debug("git churn unavailable: %s", exc)
        return None


def _normalize_churn_path(path: str) -> str:
    return path.strip().replace("\\", "/")


def _git_stdout_or_none(
    result: subprocess.CompletedProcess[str] | None,
    *,
    truncation_message: str,
) -> str | None:
    if result is not None and getattr(result, "truncated", False):
        logger.warning(truncation_message)
        return None
    if result is None or result.returncode != 0:
        return None
    return result.stdout or ""


def _count_churn_lines(output: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    for line in output.splitlines():
        path = _normalize_churn_path(line)
        if path:
            counts[path] = counts.get(path, 0) + 1
    return counts


def collect_file_churn(
    repo_root: Path, *, since_days: int = 90, timeout_s: float = 5.0
) -> dict[str, int]:
    """Count how often each file was touched in recent history.

    One bounded ``git log --name-only`` subprocess counts touches per path
    over the last ``since_days`` days. Returns ``{}`` on any failure (no
    git, timeout, non-zero exit, empty history): churn only ever boosts
    queue priority, so its absence must behave neutrally. Never raises.

    Results are cached per ``(root, HEAD, window)`` so repeated queue
    builds inside one process pay the subprocess cost once per commit.
    """
    root = Path(repo_root)
    head_output = _git_stdout_or_none(
        _run_git_at(root, timeout_s=timeout_s, args=("rev-parse", "HEAD")),
        truncation_message="git churn unavailable: HEAD output truncated",
    )
    if head_output is None:
        return {}
    head_sha = head_output.strip()
    if not head_sha:
        return {}

    cache_key = (str(root), head_sha, int(since_days))
    cached = _churn_cache.get(cache_key)
    if cached is not None:
        return dict(cached[0])

    log_output = _git_stdout_or_none(
        _run_git_at(
            root,
            timeout_s=timeout_s,
            args=(
                "log",
                f"--since={since_days} days ago",
                "--name-only",
                "--pretty=format:",
            ),
        ),
        truncation_message="git churn unavailable: log output truncated",
    )
    if log_output is None:
        return {}

    counts = _count_churn_lines(log_output)
    if counts:
        _churn_cache[cache_key] = (dict(counts), head_sha)
    return counts


__all__ = ["collect_file_churn"]
