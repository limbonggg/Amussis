"""Read-only git observation with graceful degradation."""

from __future__ import annotations

import logging
import os
import subprocess  # nosec B404
from dataclasses import dataclass
from pathlib import Path

from amussis.base.exec_resolution import (
    UnsafeToolInvocationError,
    prepare_spawn_command,
    resolve_tool_path,
)
from amussis.base.process_runner import LARGE_MAX_OUTPUT_BYTES, run_bounded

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


#: Ambient git placement/config env keys a read-only probe must never
#: inherit. ``GIT_CONFIG_PARAMETERS`` carries command-line-shaped config
#: from the environment; ``GIT_CONFIG_GLOBAL``/``GIT_CONFIG_SYSTEM``
#: redirect which config files git reads (repo-local
#: config is attacker-controlled, and an ambient redirect can point git at
#: a repo-shipped config file); ``GIT_CONFIG_NOSYSTEM`` closes the system
#: file the same way. All are neutralized by value below (``os.devnull``
#: for file redirects, empty for the parameter list — git treats an empty
#: ``GIT_CONFIG_PARAMETERS`` as no parameters, verified on git 2.56).
#: ``GIT_DIR``/``GIT_WORK_TREE`` and the other placement keys
#: (``GIT_COMMON_DIR``, ``GIT_INDEX_FILE``, ``GIT_OBJECT_DIRECTORY``,
#: ``GIT_ALTERNATE_OBJECT_DIRECTORIES``, ``GIT_NAMESPACE``) instead map
#: to ``None`` — the :func:`amussis.base.exec_resolution.build_child_env`
#: deletion sentinel: git rejects their empty spelling as an invalid path
#: (verified: ``fatal: not a git repository: ''``), so blanking them would
#: break every probe rather than unset them; only removal neutralizes them.
#: ``GIT_NO_LAZY_FETCH=1`` disables promisor lazy fetch (verified on git
#: 2.56: a blobless clone's missing blob then fails instead of fetching
#: from the repo-configured promisor remote, whose fetch may invoke
#: credential helpers/transport programs), so ``log --name-only`` on a
#: partial clone cannot silently reach the network or a repo-named
#: fetch program; the missing object simply degrades the probe.
GIT_PROBE_ENV_OVERLAY: dict[str, str | None] = {
    "GIT_CONFIG_PARAMETERS": "",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_NO_LAZY_FETCH": "1",
    "GIT_DIR": None,
    "GIT_WORK_TREE": None,
    "GIT_COMMON_DIR": None,
    "GIT_INDEX_FILE": None,
    "GIT_OBJECT_DIRECTORY": None,
    "GIT_ALTERNATE_OBJECT_DIRECTORIES": None,
    "GIT_NAMESPACE": None,
}


def read_only_git_env() -> dict[str, str | None]:
    """Env overlay for read-only git probes: neutral config + ambient keys.

    Combines the ``GIT_CONFIG_COUNT``/``KEY_n``/``VALUE_n`` pairs of
    :func:`read_only_git_config_env` (the same ``-c`` overrides, in env
    form) with :data:`GIT_PROBE_ENV_OVERLAY`. Pass the result *as the
    overlay* to ``run_bounded(env=...)`` — never pre-build it with
    ``build_child_env``: the runner rebuilds the child env from
    ``os.environ`` plus this overlay (applying the ``None`` deletions),
    while a pre-built dict passed as an overlay would let ambient
    ``GIT_DIR``/``GIT_WORK_TREE`` resurrect from ``os.environ``.
    Probe-scoped only: the ambient keys are neutralized for these
    bounded read-only probes, never stripped from children generally.

    Boundary, stated plainly: this overlay reaches only probes routed
    through this module's helpers (and ``git_churn``). Other callers
    that invoke :func:`read_only_git_argv` with a plain
    ``build_child_env()`` still inherit the ambient keys above; the
    ``-c`` argv overrides still apply there, but an ambient
    ``GIT_DIR`` can redirect such a probe at a different repository.
    """
    return {**read_only_git_config_env(), **GIT_PROBE_ENV_OVERLAY}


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
        env=read_only_git_env(),
    )


def _git_output_ok(result: subprocess.CompletedProcess[str]) -> bool:
    return result.returncode == 0 and not getattr(result, "truncated", False)


def _optional_git_output(*args: str) -> str | None:
    result = _run_git_command(*args)
    if not _git_output_ok(result):
        return None
    return (result.stdout or "").strip()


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
        if not _git_output_ok(head):
            return GitContext(available=False)
        sha = (head.stdout or "").strip()[:12]
        branch = _optional_git_output("rev-parse", "--abbrev-ref", "HEAD")
        root = _optional_git_output("rev-parse", "--show-toplevel")
        return GitContext(
            available=True,
            branch=branch,
            head_sha=sha,
            has_uncommitted=None,
            root=root,
        )
    except (
        FileNotFoundError,
        subprocess.TimeoutExpired,
        OSError,
        UnsafeToolInvocationError,
    ) as exc:
        logger.debug("git context unavailable: %s", exc)
        return GitContext(available=False)


def _run_check_ignore(
    paths: list[str], cwd: str
) -> subprocess.CompletedProcess | None:
    try:
        git_path = resolve_tool_path("git", cwd)
        if not git_path:
            raise FileNotFoundError("git not found")
        return run_bounded(
            prepare_spawn_command(
                read_only_git_argv(git_path, "-C", cwd, "check-ignore", "--stdin", "-z")
            ),
            input="\0".join(paths).encode("utf-8") + b"\0",
            capture_output=True,
            text=False,
            timeout=_GIT_TIMEOUT,
            env=read_only_git_env(),
            scan_root=cwd,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError, ValueError) as exc:
        logger.debug("git check-ignore unavailable: %s", exc)
        return None


def _parse_ignored_output(result: subprocess.CompletedProcess) -> set[str]:
    if getattr(result, "truncated", False):
        logger.warning(
            "git check-ignore output truncated; treating paths as not ignored"
        )
        return set()
    if result.returncode != 0:
        return set()
    raw = (
        result.stdout
        if isinstance(result.stdout, bytes)
        else (result.stdout or "").encode("utf-8", "replace")
    )
    return set(raw.decode("utf-8", errors="replace").split("\0"))


def git_ignored_paths(paths: list[str], cwd: str) -> set[str]:
    """Return the subset of ``paths`` (relative to ``cwd``) that git ignores.

    Empty when git is missing or ``cwd`` is not inside a repository.
    """
    if not paths:
        return set()
    result = _run_check_ignore(paths, cwd)
    if result is None:
        return set()
    ignored = _parse_ignored_output(result)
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
            env=read_only_git_env(),
        )
        if getattr(result, "truncated", False):
            logger.warning("gh pr edit unavailable: output truncated")
            return False
        if result.returncode != 0:
            logger.warning("gh pr edit failed: %s", (result.stderr or "").strip())
            return False
        return True
    except (
        FileNotFoundError,
        subprocess.TimeoutExpired,
        OSError,
        UnsafeToolInvocationError,
    ) as exc:
        logger.warning("gh pr edit unavailable: %s", exc)
        return False




class GitChangedFilesError(RuntimeError):
    """Raised when ``git diff`` cannot determine changed files for a ref."""


def validate_git_ref(git_ref: object) -> str:
    """Validate a user-supplied git ref and reject option-injection spellings."""
    if not isinstance(git_ref, str):
        raise ValueError("git ref must be a non-empty string")
    cleaned = git_ref.strip()
    if not cleaned:
        raise ValueError("git ref must not be empty")
    if cleaned.startswith("-"):
        raise ValueError(
            f"invalid git ref {cleaned!r}: refs must not start with '-'"
        )
    if "\x00" in cleaned or "\n" in cleaned or "\r" in cleaned:
        raise ValueError(f"invalid git ref {cleaned!r}: contains control characters")
    return cleaned


def _run_git_diff(
    git_path: str,
    root: Path,
    validated_ref: str,
    untrusted_project: bool,
) -> subprocess.CompletedProcess:
    diff_range = (
        (validated_ref, "HEAD", "--")
        if untrusted_project
        else (validated_ref, "--")
    )
    try:
        return run_bounded(
            prepare_spawn_command(
                read_only_git_argv(
                    git_path,
                    "-C",
                    str(root),
                    "diff",
                    "--name-only",
                    "--relative",
                    "-z",
                    "--no-ext-diff",
                    "--no-textconv",
                    "--no-renames",
                    "--diff-filter=ACDMRT",
                    *diff_range,
                )
            ),
            capture_output=True,
            text=False,
            timeout=_GIT_TIMEOUT * 3,
            max_output_bytes=LARGE_MAX_OUTPUT_BYTES,
            env=read_only_git_env(),
            scan_root=root,
        )
    except subprocess.TimeoutExpired as exc:
        raise GitChangedFilesError(
            f"git diff timed out after {_GIT_TIMEOUT * 3} seconds"
        ) from exc
    except (OSError, UnsafeToolInvocationError) as exc:
        raise GitChangedFilesError(f"failed to run git diff: {exc}") from exc


def _diff_failure_message(result: subprocess.CompletedProcess, validated_ref: str) -> str:
    stderr_raw = result.stderr
    stderr_text = (
        stderr_raw.decode("utf-8", errors="replace").strip()
        if isinstance(stderr_raw, bytes)
        else str(stderr_raw or "").strip()
    )
    first_line = stderr_text.splitlines()[0].strip() if stderr_text else ""
    detail = f": {first_line[:200]}" if first_line else ""
    return (
        f"git diff failed for ref {validated_ref!r} "
        f"(exit {result.returncode}){detail}"
    )


def _checked_diff_result(
    result: subprocess.CompletedProcess, validated_ref: str
) -> None:
    if getattr(result, "truncated", False):
        raise GitChangedFilesError("git diff output exceeded size cap")
    if result.returncode != 0:
        raise GitChangedFilesError(_diff_failure_message(result, validated_ref))


def _normalized_diff_paths(stdout_raw: object) -> list[str]:
    stdout_bytes = (
        stdout_raw
        if isinstance(stdout_raw, bytes)
        else str(stdout_raw or "").encode("utf-8", errors="replace")
    )
    entries = stdout_bytes.decode("utf-8", errors="surrogateescape").split("\0")
    normalized: set[str] = set()
    for entry in entries:
        if not entry:
            continue
        cleaned = entry.replace("\\", "/").removeprefix("./")
        if cleaned:
            normalized.add(cleaned)
    return sorted(normalized)


def list_changed_files_since(
    project_root: Path,
    git_ref: str,
    untrusted_project: bool = False,
) -> list[str]:
    """Return sorted project-relative POSIX paths changed since *git_ref*.

    Runs ``git diff --name-only --relative -z --no-ext-diff --no-textconv
    --no-renames --diff-filter=ACDMRT <git_ref> --`` using
    :func:`read_only_git_argv` and :func:`read_only_git_env`. Because
    ``git diff <ref> --`` diffs *git_ref* against the working tree, this
    includes committed changes since *git_ref* as well as staged and unstaged
    modifications to tracked files. ``--no-renames`` is required so a rename
    yields both its deleted source path and its added destination path
    (rename detection otherwise reports only the destination).

    When *untrusted_project* is ``True``, diffs tree-to-tree
    (``<git_ref> HEAD --``) instead of against the working tree so repository-
    defined ``filter.<name>.clean`` commands cannot be triggered during
    worktree conversion.

    Raises :class:`ValueError` if *git_ref* is empty or starts with ``-``
    (preventing git option injection), and :class:`GitChangedFilesError` if
    git is unavailable, times out, truncates output, or rejects *git_ref*.
    """
    validated_ref = validate_git_ref(git_ref)
    root = Path(project_root)
    git_path = resolve_tool_path("git", root)
    if not git_path:
        raise GitChangedFilesError("git executable not found")
    result = _run_git_diff(git_path, root, validated_ref, untrusted_project)
    _checked_diff_result(result, validated_ref)
    return _normalized_diff_paths(result.stdout)


__all__ = [
    "GIT_PROBE_ENV_OVERLAY",
    "GitChangedFilesError",
    "GitContext",
    "list_changed_files_since",
    "validate_git_ref",
    "READ_ONLY_GIT_CONFIG",
    "detect_git_context",
    "git_ignored_paths",
    "read_only_git_argv",
    "read_only_git_config_env",
    "read_only_git_env",
    "update_pr_body",
]
