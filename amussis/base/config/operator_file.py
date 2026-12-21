"""Private, atomic persistence for the operator-scoped config document.

The operator config carries trust pins and home paths, so it is written like
the anchor key beside it: a 0700 directory and a 0600 file, with the mode set
on the temp fd *before* the rename. Kept out of
:mod:`amussis.base.config.operator` -- the public facade -- so that module
stays within its size ratchet.
"""

from __future__ import annotations

import contextlib
import os
import stat
import tempfile
from pathlib import Path

from amussis.base.discovery.file_paths import fsync_dir

OPERATOR_LOCK_TIMEOUT: float = 30.0

_OPERATOR_DIR_MODE = 0o700
_OPERATOR_FILE_MODE = 0o600

__all__ = [
    "OPERATOR_LOCK_TIMEOUT",
    "ensure_operator_directory",
    "operator_lock_path",
    "write_operator_config",
]


def operator_lock_path(p: Path) -> Path:
    """The sidecar lock guarding *p*, beside the file like the state/plan locks."""
    return p.with_suffix(".json.lock")


def _operator_file_mode(p: Path) -> int:
    """Mode the operator document should end up with.

    A new operator config is private (0600), like the anchor key beside it: it
    carries trust pins and home paths, not report content. An existing
    destination keeps its mode, so an operator who deliberately narrowed (or
    widened, e.g. for a shared service account) it is not overridden.
    """
    try:
        return stat.S_IMODE(p.stat().st_mode)
    except OSError:
        return _OPERATOR_FILE_MODE


def ensure_operator_directory(p: Path) -> None:
    """Create the operator config directory 0700 when it does not exist.

    Must run *before* the sidecar lock: the lock primitive creates the parent
    with the default mode (0777 & ~umask), and a directory created that way
    already exists by the time the config write runs. Only a directory this
    code creates is tightened; an existing one is the operator's.
    """
    parent = p.parent
    if parent.exists():
        return
    parent.mkdir(parents=True, exist_ok=True, mode=_OPERATOR_DIR_MODE)
    if os.name != "nt":
        # mkdir's mode is filtered by the umask; the directory holds secrets.
        os.chmod(parent, _OPERATOR_DIR_MODE)


def write_operator_config(p: Path, content: str) -> None:
    """Persist the operator document atomically with owner-only permissions.

    ``safe_write_text`` gives a *new* file ``0666 & ~umask`` (typically 0644),
    which exposes trust pins and home paths to every local user. Here the
    directory is created 0700 and the temp file's mode is set on its fd
    *before* the rename, so the destination is never observable with a wider
    mode -- the same temp+fsync+rename as every other state artifact, with the
    privacy of the anchor key.
    """
    parent = p.parent
    ensure_operator_directory(p)
    fd, tmp = tempfile.mkstemp(dir=parent, prefix=p.name + ".", suffix=".tmp")
    fd_owned = True
    try:
        if os.name != "nt":
            os.fchmod(fd, _operator_file_mode(p))
        fd_owned = False
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, p)
    except BaseException:
        if fd_owned:
            with contextlib.suppress(OSError):
                os.close(fd)
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    fsync_dir(parent)
