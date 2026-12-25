"""Filesystem cleanup for disposable test sandboxes.

``shutil.rmtree`` refuses symlinks, but on Windows a directory junction
reports ``is_dir(follow_symlinks=False)`` as true and ``islink()`` as false,
so it recurses through the junction and deletes the real target.  Sandbox
teardown must remove links and reparse points as entries before their target
can be visited.
"""

from __future__ import annotations

import logging
import os
import stat
from pathlib import Path

logger = logging.getLogger(__name__)

_REPARSE_POINT_FLAG = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def _is_link_or_junction(path: Path) -> bool:
    """True for a symlink or a Windows reparse point (e.g. directory junction)."""
    try:
        if os.path.islink(path):
            return True
        st = os.lstat(path)
    except OSError:
        return False
    return bool(getattr(st, "st_file_attributes", 0) & _REPARSE_POINT_FLAG)


def _unlink_entry(path: Path) -> None:
    """Remove a link, junction or file without descending into its target."""
    last_error: OSError | None = None
    for remove in (os.unlink, os.rmdir):
        try:
            remove(path)
            return
        except FileNotFoundError:
            return
        except OSError as exc:
            last_error = exc
    logger.debug("could not remove sandbox link %s: %s", path, last_error)


def remove_sandbox_tree(root: Path, *, restore_os_name: str | None = None) -> None:
    """Delete *root* without following symlinks or Windows junctions.

    Every link or reparse point is removed as an entry before its target can
    be visited.  Unreadable entries are skipped rather than aborting teardown.
    """
    if restore_os_name is not None:
        os.name = restore_os_name
    if not os.path.lexists(root):
        return
    if _is_link_or_junction(root):
        _unlink_entry(root)
        return
    pending: list[tuple[Path, bool]] = [(root, False)]
    while pending:
        path, expanded = pending.pop()
        if not expanded:
            if _is_link_or_junction(path):
                _unlink_entry(path)
                continue
            try:
                is_directory = path.is_dir()
            except OSError as exc:
                logger.debug("skipping unreadable sandbox path %s: %s", path, exc)
                continue
            if not is_directory:
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    logger.debug(
                        "could not remove sandbox file %s: %s", path, exc
                    )
                continue
            pending.append((path, True))
            try:
                entries = list(path.iterdir())
            except OSError as exc:
                logger.debug(
                    "could not list sandbox directory %s: %s", path, exc
                )
                continue
            pending.extend((entry, False) for entry in entries)
            continue
        try:
            path.rmdir()
        except FileNotFoundError:
            pass
        except OSError as exc:
            logger.debug("could not remove sandbox directory %s: %s", path, exc)
