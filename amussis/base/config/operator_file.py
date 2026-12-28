"""Private, atomic persistence for the operator-scoped config document.

The operator config carries trust pins and home paths, so it is written like
the anchor key beside it: a 0600 file, with the mode set on the temp fd
*before* the rename, in a directory created 0700 when missing. The default
amussis-owned directory is tightened when pre-existing; an arbitrary existing
parent named by ``AMUSSIS_OPERATOR_CONFIG`` is left untouched. Kept out of
:mod:`amussis.base.config.operator` -- the public facade -- so that module
stays within its size ratchet.
"""

from __future__ import annotations

import contextlib
import logging
import os
import stat
import tempfile
from pathlib import Path

from amussis.base.discovery.file_paths import fsync_dir
from amussis.base.log_fallbacks import log_best_effort_failure

from .operator_paths import _default_operator_config_path

logger = logging.getLogger(__name__)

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
    destination is kept owner-only too: group and other bits are always
    stripped while the owner's own bits are preserved (a deliberately
    read-only 0400 stays 0400). Pre-fix configs written 0644 by the old
    ``safe_write_text`` path must not stay readable by any other local user,
    and an identical-content save uses the same policy.
    """
    try:
        mode = stat.S_IMODE(p.stat().st_mode)
    except OSError:
        return _OPERATOR_FILE_MODE
    return mode & ~0o077


def _is_default_operator_directory(p: Path) -> bool:
    """True when *p* is the default amussis-owned operator config directory."""
    try:
        return p.resolve() == _default_operator_config_path().parent
    except (OSError, RuntimeError):
        return False


def ensure_operator_directory(p: Path) -> None:
    """Ensure the operator config directory exists, creating it owner-only.

    Must run *before* the sidecar lock: the lock primitive creates the parent
    with the default mode (0777 & ~umask), and a directory created that way
    already exists by the time the config write runs.

    A missing directory is created 0700 and then chmodded on POSIX because
    ``mkdir`` is filtered by the umask. With ``parents=True`` that mode applies
    only to the leaf (the operator directory); missing ancestors are created
    with the process-umask default and left alone. A pre-existing directory is
    tightened to owner-only bits only when it is the default amussis-owned
    directory (``<config-home>/amussis``): a parent named by
    ``AMUSSIS_OPERATOR_CONFIG`` (for example ``~/.config`` or ``$HOME``)
    belongs to the caller and is left untouched.
    """
    parent = p.parent
    try:
        parent.mkdir(parents=True, exist_ok=False, mode=_OPERATOR_DIR_MODE)
    except FileExistsError:
        if not parent.is_dir():
            raise
        if _is_default_operator_directory(parent):
            _tighten_existing_mode(parent)
        return
    if os.name != "nt":
        # mkdir's mode is filtered by the umask; the directory holds secrets.
        os.chmod(parent, _OPERATOR_DIR_MODE)


def _tighten_existing_mode(p: Path) -> None:
    """Reduce an existing operator config file or managed directory to owner-only.

    A save whose content already matches the document skips the atomic
    rewrite, so this is where an over-permissive pre-fix file (typically
    0644 from ``safe_write_text``) is repaired, and where a pre-existing
    default amussis-owned directory is tightened: group and other bits are
    stripped, while the owner's own bits are left as set (0400 stays 0400).
    """
    if os.name == "nt":
        return
    try:
        mode = stat.S_IMODE(p.stat().st_mode)
    except OSError:
        return
    target = mode & ~0o077
    if target != mode:
        os.chmod(p, target)


def write_operator_config(p: Path, content: str) -> None:
    """Persist the operator document atomically with owner-only permissions.

    ``safe_write_text`` gives a *new* file ``0666 & ~umask`` (typically 0644),
    which exposes trust pins and home paths to every local user. Here the
    operator config directory is created 0700 when missing (a pre-existing
    default amussis directory is tightened; an arbitrary pre-existing parent
    is left untouched) and the temp file's mode is set on its fd *before* the
    rename, so the destination is never observable with a wider mode -- the
    same temp+fsync+rename as every other state artifact, with the privacy of
    the anchor key. A save whose content matches the existing document skips
    the rewrite but still tightens an over-permissive file mode to owner-only.
    """
    parent = p.parent
    ensure_operator_directory(p)
    try:
        if p.read_text(encoding="utf-8") == content:
            _tighten_existing_mode(p)
            return
    except (OSError, UnicodeDecodeError) as exc:
        log_best_effort_failure(
            logger, "read the existing operator config before rewrite", exc
        )
    fd, tmp = tempfile.mkstemp(dir=parent, prefix=p.name + ".", suffix=".tmp")
    fd_owned = True
    try:
        if os.name != "nt":
            os.fchmod(fd, _operator_file_mode(p))
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            # fdopen took ownership of fd only after it returned a handle;
            # a failure before this line must still close the raw fd.
            fd_owned = False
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
