"""Read-only git observation with graceful degradation."""

from __future__ import annotations

import logging
import os
import subprocess  # nosec B404
from dataclasses import dataclass
from pathlib import Path

from amussis.base.exec_resolution import (
    build_child_env,
    prepare_spawn_command,
    resolve_tool_path,
)
from amussis.base.process_runner import run_bounded

logger = logging.getLogger(__name__)

_GIT_TIMEOUT = 5

#: ``-c`` overrides prepended to every read-only git probe argv. Probes run
#: with the scanned repository as their working tree, so repo-local config
#: (``.git/config`` plus anything it includes) is attacker-controlled and
#: can name executables: probes may consult the ``core.fsmonitor``
#: program or fire hooks (e.g. ``post-index-change``), and ``log``
#: verifies commit signatures through the configured ``gpg.program``
#: (or its openpgp/ssh/x509 variants) when repo config sets
#: ``log.showSignature=true``. Command-line config outranks local
#: and included config for these single-valued keys, so these overrides
#: stop those execution paths while leaving the operator's unrelated global
#: configuration untouched. ``os.devnull`` is the cross-platform null path
#: (``/dev/null`` on POSIX, ``nul`` on Windows): as a hooks directory it
#: contains no hooks on either platform. Attributes get the same
#: treatment: the repo-configured attributes file is replaced with the
#: null device above. No further knobs are overridden — the supported
#: probed subcommands (``rev-parse``, ``log --name-only``,
#: ``check-ignore``, ``ls-files``, ``config --get``) have piped stdout
#: (no pager), no remote operation (no credential helper), and no patch
#: output (no diff/textconv driver). ``status`` is deliberately *not*
#: a supported probe: it content-checks worktree files and can execute
#: a repo-defined clean filter named by ``$GIT_DIR/info/attributes``
#: (highest precedence, no generic opt-out), so working-tree dirt is
#: not measured by Amussis at all — see
#: :attr:`GitContext.has_uncommitted`.
READ_ONLY_GIT_CONFIG: tuple[str, ...] = (
    "-c",
    "core.fsmonitor=false",
    "-c",
    f"core.hooksPath={os.devnull}",
    "-c",
    "log.showSignature=false",
    "-c",
    f"core.attributesFile={os.devnull}",
)

def read_only_git_argv(git_path: str, *args: str) -> list[str]:
    """Argv for a read-only git observation against an untrusted repo.

    *git_path* is the already-resolved executable; *args* are the
    probe's own global options and subcommand, placed after the
    :data:`READ_ONLY_GIT_CONFIG` overrides.

    This is *not* a generic safe wrapper for arbitrary git
    subcommands: the overrides only neutralize the execution paths
    named above for the subcommands Amussis actually invokes through
    this seam (``rev-parse``, ``log --name-only``, ``check-ignore``,
    ``ls-files``, ``config --get``). Any new subcommand must be
    analysed first for repo-controlled execution (filters, hooks,
    textconv/pager/credential helpers, fsmonitor, signature programs,
    ``$GIT_DIR/info/attributes``, ...) before it may use this factory.
    In particular ``status`` must never be routed here: no override
    stops it executing a clean filter from ``info/attributes``.
    """
    return [git_path, *READ_ONLY_GIT_CONFIG, *args]


def read_only_git_config_env() -> dict[str, str]:
    """Env overlay neutralizing git config for non-git probes (``gh``).

    ``gh`` invokes git subprocesses of its own, so the ``-c`` argv
    overrides of :func:`read_only_git_argv` cannot reach it; the
    ``GIT_CONFIG_COUNT``/``KEY_n``/``VALUE_n`` environment form carries
    the same pairs (env config outranks repo-local config). Feed the
    result to :func:`build_child_env` so scrubbing still runs last.
    ``GIT_CONFIG_COUNT`` bounds how many entries git reads, so ambient
    higher indices beyond the count are inert.
    """
    pairs = [
        READ_ONLY_GIT_CONFIG[index + 1]
        for index, token in enumerate(READ_ONLY_GIT_CONFIG)
        if token == "-c"
    ]
    env = {"GIT_CONFIG_COUNT": str(len(pairs))}
    for index, pair in enumerate(pairs):
        key, _, value = pair.partition("=")
        env[f"GIT_CONFIG_KEY_{index}"] = key
        env[f"GIT_CONFIG_VALUE_{index}"] = value
    return env


@dataclass(frozen=True)
class GitContext:
    available: bool
    branch: str | None = None
    head_sha: str | None = None
    # ``None`` means working-tree cleanliness was *not measured*
    # (Amussis no longer runs ``git status``; see ``detect_git_context``).
    # It never means "clean".
    has_uncommitted: bool | None = None
    root: str | None = None


def _run_git_command(*args: str) -> subprocess.CompletedProcess[str]:
    git_path = resolve_tool_path("git", Path.cwd())
    if not git_path:
        raise FileNotFoundError("git not found")
    return run_bounded(
        prepare_spawn_command(read_only_git_argv(git_path, *args)),
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT,
        env=build_child_env(),
    )


def detect_git_context() -> GitContext:
    """Detect current git context (branch and HEAD only).

    Returns ``available=False`` when git is missing or not in a repo.
    ``has_uncommitted`` is always ``None`` (not measured): probing
    dirt with ``git status`` can execute a repo-defined clean filter
    via ``$GIT_DIR/info/attributes``, which no config override or
    ``--attr-source`` disables, so Amussis does not probe cleanliness.
    """
    try:
        head = _run_git_command("rev-parse", "HEAD")
        if head.returncode != 0 or getattr(head, "truncated", False):
            return GitContext(available=False)

        sha = (head.stdout or "").strip()[:12]

        branch_result = _run_git_command("rev-parse", "--abbrev-ref", "HEAD")
        branch = (
            (branch_result.stdout or "").strip()
            if branch_result.returncode == 0
            and not getattr(branch_result, "truncated", False)
            else None
        )

        root_result = _run_git_command("rev-parse", "--show-toplevel")
        root = (
            (root_result.stdout or "").strip()
            if root_result.returncode == 0
            and not getattr(root_result, "truncated", False)
            else None
        )
        return GitContext(
            available=True,
            branch=branch,
            head_sha=sha,
            has_uncommitted=None,
            root=root,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
        logger.debug("git context unavailable: %s", exc)
        return GitContext(available=False)


def git_ignored_paths(paths: list[str], cwd: str) -> set[str]:
    """Return the subset of ``paths`` (relative to ``cwd``) that git ignores.

    Empty when git is missing or ``cwd`` is not inside a repository.
    """
    if not paths:
        return set()
    try:
        git_path = resolve_tool_path("git", cwd)
        if not git_path:
            raise FileNotFoundError("git not found")
        result = run_bounded(
            prepare_spawn_command(
                read_only_git_argv(git_path, "-C", cwd, "check-ignore", "--stdin", "-z")
            ),
            input="\0".join(paths).encode("utf-8") + b"\0",
            capture_output=True,
            text=False,
            timeout=_GIT_TIMEOUT,
            env=build_child_env(),
            scan_root=cwd,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError, ValueError) as exc:
        logger.debug("git check-ignore unavailable: %s", exc)
        return set()
    if result.returncode != 0 or getattr(result, "truncated", False):
        return set()
    raw = result.stdout if isinstance(result.stdout, bytes) else (result.stdout or "").encode("utf-8", "replace")
    ignored = set(raw.decode("utf-8", errors="replace").split("\0"))
    return {path for path in paths if path in ignored}


def update_pr_body(pr_number: int, body: str) -> bool:
    """Update PR description via ``gh pr edit``.  Returns True on success."""
    try:
        gh_path = resolve_tool_path("gh", Path.cwd())
        if not gh_path:
            raise FileNotFoundError("gh not found")
        result = run_bounded(
            prepare_spawn_command(
                [gh_path, "pr", "edit", str(pr_number), "--body", body]
            ),
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT * 3,
            env=build_child_env(read_only_git_config_env()),
        )
        if getattr(result, "truncated", False):
            logger.warning("gh pr edit unavailable: output truncated")
            return False
        if result.returncode != 0:
            logger.warning("gh pr edit failed: %s", (result.stderr or "").strip())
            return False
        return True
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
        logger.warning("gh pr edit unavailable: %s", exc)
        return False


__all__ = [
    "GitContext",
    "READ_ONLY_GIT_CONFIG",
    "detect_git_context",
    "git_ignored_paths",
    "read_only_git_argv",
    "read_only_git_config_env",
    "update_pr_body",
]
