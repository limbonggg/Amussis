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
import os
import stat
import sys
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path

from amussis.base.exception_sets import EXIT_FAILURE, CommandError

#: Errnos that mean "another process holds it": retry until the deadline.
LOCK_RETRY_ERRNOS = frozenset(
    {
        errno.EACCES,
        errno.EAGAIN,
        getattr(errno, "EDEADLK", errno.EACCES),
    }
)

#: Errnos that say the lock *path* has the wrong shape, so removing it fixes it.
#: EISDIR/ENOTDIR on POSIX; Windows reports a directory to ``_wopen`` as EACCES,
#: which is why the check below also asks the filesystem.
LOCK_PATH_ERRNOS = frozenset(
    {
        errno.EISDIR,
        getattr(errno, "ENOTDIR", errno.EISDIR),
    }
)

#: The symlinked-final-component case. ``O_NOFOLLOW`` reports ELOOP on
#: Linux/macOS but FreeBSD documents EMLINK for the same condition, so both are
#: treated as the symlink refusal. The ``lstat`` fallback used where
#: ``O_NOFOLLOW`` does not exist synthesizes ELOOP so both branches share one
#: message. Empty only on a build defining neither code; the refusal still
#: happens there, only the message loses its bespoke remedy.
_LOCK_SYMLINK_ERRNO: int | None = getattr(errno, "ELOOP", None)
_LOCK_SYMLINK_ERRNOS: frozenset[int] = frozenset(
    code
    for code in (_LOCK_SYMLINK_ERRNO, getattr(errno, "EMLINK", None))
    if code is not None
)

#: Read once so a test can pin the fallback branch on a platform that *does*
#: expose ``O_NOFOLLOW``. 0 means "open without it and check ``lstat`` first".
_NOFOLLOW_FLAG: int = getattr(os, "O_NOFOLLOW", 0)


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
        # The kernel refuses a symlinked final component without following it
        # (ELOOP), so the target is neither created nor truncated.
        return os.open(str(lock_path), flags | _NOFOLLOW_FLAG)
    # Windows has no ``O_NOFOLLOW``. Check the final component first; the
    # lstat/open window is a race only another local process can win, and that
    # process could replace the sidecar outright anyway. It does close the
    # shipped-link case, which is the one a repository controls.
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
    return os.open(str(lock_path), flags)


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
        # Bespoke, not the generic permission/directory remedy below: the open
        # failed because the derived lock path is a link, and telling the user
        # to fix "permissions or disk" (or to treat it as a stale file) would
        # send them after a problem that does not exist. Refused rather than
        # followed because a repository can ship the link and the target can be
        # outside the scanned tree.
        remedy = (
            "The lock path is (or resolves through) a symbolic link, which is "
            "refused. A lock file is a sidecar amussis creates beside the "
            "state; it is never followed, because following it would lock a "
            "file outside the project. Remove the link and retry."
        )
    else:
        # Deleting the lock is the remedy only when the *path* is wrong. For
        # EACCES/ENOSPC/EMFILE the file may be a live lock another process
        # holds; unlinking it on POSIX lets the next process create a fresh
        # inode and lock that, which is two holders and silent lost updates.
        # ``is_dir`` covers the Windows directory case without depending on its
        # errno.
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
    - another holder keeps it past ``timeout`` -> ``TimeoutError``, so callers
      that can degrade still can.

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
                # ``TimeoutError`` subclasses ``OSError``, so a seam or platform
                # that reports contention this way must pass through untouched:
                # it is the contract degrade-capable callers catch, and turning
                # it into "could not open the lock" would tell the user to fix a
                # permission problem that does not exist.
                if isinstance(exc, TimeoutError):
                    raise
                if exc.errno not in LOCK_RETRY_ERRNOS:
                    # e.g. EISDIR, ENOLCK, EPERM: retrying cannot succeed, and
                    # a bare OSError here reaches cli.main as a traceback.
                    raise lock_error(lock_path, exc, label=label) from exc
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        f"Could not acquire {label} lock within {timeout}s. "
                        "Another amussis command may be running."
                    ) from None
                time.sleep(0.1)
        yield
    finally:
        try:
            release(lock_fd)
        except OSError:
            pass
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
