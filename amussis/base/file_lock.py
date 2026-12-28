"""Advisory file locking shared by the state and plan write doors.

Both persistence layers guard a read-modify-write with an exclusive lock on a
sidecar file (``state.json.lock`` / ``plan.lock``). The two copies had already
drifted once -- the plan lock translated an unusable lock path into a
``CommandError`` and the state lock leaked a bare ``OSError``, which reached
``cli.main`` as a traceback -- so the mechanism lives here and both modules
delegate. The *messages* stay with the caller through ``label`` ("state" or
"plan"), because they are pinned by tests and read by users.
"""

from __future__ import annotations

import contextlib
import errno
import logging
import os
import stat
import sys
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path

from amussis.base.exception_sets import EXIT_FAILURE, CommandError, LockTimeoutError
from amussis.base.log_fallbacks import log_best_effort_failure

logger = logging.getLogger(__name__)

LOCK_RETRY_ERRNOS = frozenset(
    {
        errno.EACCES,
        errno.EAGAIN,
        getattr(errno, "EDEADLK", errno.EACCES),
    }
)

LOCK_PATH_ERRNOS = frozenset(
    {
        errno.EISDIR,
        getattr(errno, "ENOTDIR", errno.EISDIR),
    }
)

_LOCK_SYMLINK_ERRNO: int | None = getattr(errno, "ELOOP", None)
_LOCK_SYMLINK_ERRNOS: frozenset[int] = frozenset(
    code
    for code in (_LOCK_SYMLINK_ERRNO, getattr(errno, "EMLINK", None))
    if code is not None
)

_NOFOLLOW_FLAG: int = getattr(os, "O_NOFOLLOW", 0)

_LOCK_FILE_MODE = 0o600


def _open_lock_file(lock_path: Path) -> int:
    """Open the lock sidecar for read/write, refusing a symlinked final component.

    A lock path is *derived* from the document it guards
    (``state.json`` -> ``state.json.lock``), so a repository can ship a symlink
    at that derived name and the entry checks in
    ``cli._refuse_untrusted_state_dir`` never see it. Plain ``os.open`` follows
    the link, so the scan creates and locks a file outside the scanned tree --
    the state path itself can be clean.

    The refusal is unconditional, not "only when the link resolves outside the
    project": this module is the shared primitive for the state, plan and
    operator-config locks and does not know the scanned root, and a lock sidecar
    is a file amussis creates beside the document, never operator data a
    legitimate layout would keep behind a link. Refusing every link also keeps
    the check atomic -- there is no resolve-then-compare window a swap can win.
    """
    flags = os.O_CREAT | os.O_RDWR
    if _NOFOLLOW_FLAG:
        return os.open(str(lock_path), flags | _NOFOLLOW_FLAG, _LOCK_FILE_MODE)
    try:
        existing = os.lstat(str(lock_path))
    except FileNotFoundError:
        pass
    else:
        if stat.S_ISLNK(existing.st_mode):
            raise OSError(
                _LOCK_SYMLINK_ERRNO if _LOCK_SYMLINK_ERRNO is not None else errno.EINVAL,
                "the lock path is a symbolic link",
                str(lock_path),
            )
    return os.open(str(lock_path), flags, _LOCK_FILE_MODE)


def acquire_exclusive(lock_fd: int) -> None:
    """Take a non-blocking exclusive lock on ``lock_fd``; raises ``OSError`` if held."""
    if sys.platform == "win32":
        import msvcrt

        msvcrt.locking(lock_fd, msvcrt.LK_NBLCK, 1)
        return

    import fcntl

    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def release_exclusive(lock_fd: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        msvcrt.locking(lock_fd, msvcrt.LK_UNLCK, 1)
        return

    import fcntl

    fcntl.flock(lock_fd, fcntl.LOCK_UN)


def lock_error(lock_path: Path, exc: OSError, *, label: str) -> CommandError:
    """Translate an unusable lock file into the CLI error the user can act on.

    ``cli.main`` catches only ``CommandError``, so a raw ``OSError`` from the
    lock escaped as a traceback: a ``plan.lock`` or ``state.json.lock`` left
    behind as a *directory* crashed the command with ``IsADirectoryError``,
    printed a stack dump, and left the plan/state unreconciled.

    ``label`` is the file the lock guards ("state" or "plan"); it names the
    lock in the message so two locks in one command are distinguishable.
    """
    if exc.errno in _LOCK_SYMLINK_ERRNOS:
        remedy = (
            "The lock path is (or resolves through) a symbolic link, which is "
            "refused. A lock file is a sidecar amussis creates beside the "
            "state; it is never followed, because following it would lock a "
            "file outside the project. Remove the link and retry."
        )
    else:
        removable = exc.errno in LOCK_PATH_ERRNOS or lock_path.is_dir()
        remedy = (
            f"If {lock_path} is a stale file or directory left by an interrupted "
            "amussis command, delete it and retry."
            if removable
            else "Fix the permission or disk problem above and retry."
        )
    return CommandError(
        f"Could not open the {label} lock {lock_path} ({exc}). {remedy}",
        exit_code=EXIT_FAILURE,
    )


@contextmanager
def exclusive_file_lock(
    lock_path: Path,
    *,
    timeout: float,
    label: str,
    acquire: Callable[[int], None] = acquire_exclusive,
    release: Callable[[int], None] = release_exclusive,
) -> Generator[None, None, None]:
    """Hold an exclusive advisory lock on ``lock_path``, retrying until ``timeout``.

    A blocking ``msvcrt.LK_LOCK`` / ``flock`` made a second invocation hang
    forever instead of reporting the contention, so acquisition is non-blocking
    and retried.

    Failure contracts, both of which ``cli.main`` needs:
    - the lock cannot be opened or locked at all (a directory in its place, an
      unsupported filesystem, a permission problem) -> ``CommandError`` exit 1
      naming the path and the remedy, with ``__cause__`` preserved. A lock path
      whose final component is a symbolic link is refused the same way instead
      of being followed: the path is derived, so a repository can ship the link
      and the target may be outside the scanned tree;
    - another holder keeps it past ``timeout`` -> :class:`LockTimeoutError`,
      a ``TimeoutError`` subclass in the CLI taxonomy (exit ``3``), so
      ``cli.main`` reports the lock wait instead of a traceback and callers
      that can degrade still catch ``TimeoutError``.

    Always releases, including on the error path: an exception while the
    document is half-mutated must not strand the lock for the next invocation.

    ``acquire``/``release`` are seams: the state layer passes its own
    ``_acquire_state_lock``/``_release_state_lock``, which tests patch.
    """
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_fd = _open_lock_file(lock_path)
    except OSError as exc:
        raise lock_error(lock_path, exc, label=label) from exc
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                acquire(lock_fd)
                break
            except OSError as exc:
                if isinstance(exc, TimeoutError):
                    raise
                if exc.errno not in LOCK_RETRY_ERRNOS:
                    raise lock_error(lock_path, exc, label=label) from exc
                if time.monotonic() >= deadline:
                    raise LockTimeoutError(
                        f"Could not acquire {label} lock within {timeout}s. "
                        "Another amussis command may be running.",
                        details={"lock": label, "timeout_seconds": timeout},
                    ) from None
                time.sleep(0.1)
        yield
    finally:
        try:
            release(lock_fd)
        except OSError as exc:
            log_best_effort_failure(logger, f"release the {label} lock", exc)
        with contextlib.suppress(OSError):
            os.close(lock_fd)


__all__ = [
    "LOCK_PATH_ERRNOS",
    "LOCK_RETRY_ERRNOS",
    "acquire_exclusive",
    "exclusive_file_lock",
    "lock_error",
    "release_exclusive",
]
