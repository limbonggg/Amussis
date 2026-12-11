"""Content hashing and cache helpers for review."""

from __future__ import annotations

import hashlib
import os
import stat

from amussis.intelligence.review.selection_cache import (
    count_fresh,
    count_stale,
    get_file_issues,
)

_MAX_HASH_FILE_BYTES = 10 * 1024 * 1024
_HASH_CHUNK_BYTES = 64 * 1024

# Open first, validate the descriptor: never stat-then-open by pathname,
# where a swap in between could substitute a FIFO (blocking open) or an
# outside symlink (hashing foreign content). O_NONBLOCK makes opening a
# FIFO/device return immediately so fstat can reject it; it has no effect
# on regular-file reads. O_NOFOLLOW refuses a final-component symlink
# instead of following it to whatever it points at now.
_HASH_OPEN_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_CLOEXEC", 0)
)


def hash_file(filepath: str) -> str:
    """Return the first 16 hex chars of the file's SHA-256 content hash.

    The path is opened first and every check runs against the open
    descriptor (``os.fstat``): only regular files up to
    ``_MAX_HASH_FILE_BYTES`` are read, streamed in chunks. A non-regular
    descriptor (device, FIFO, directory), a symlink refused by
    ``O_NOFOLLOW``, or an oversized file returns ``""`` -- the same
    sentinel cache readers use for absence: callers must treat the empty
    string as "content hash unavailable", never as a real digest.
    Unreadable files (missing, permission denied, I/O error) also return
    ``""``. Because validation and reading share one descriptor, a
    pathname swap after the open cannot redirect the hash.
    """
    try:
        fd = os.open(filepath, _HASH_OPEN_FLAGS)
    except (OSError, ValueError):
        return ""
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_HASH_FILE_BYTES:
            return ""
        hasher = hashlib.sha256()
        total = 0
        while chunk := os.read(fd, _HASH_CHUNK_BYTES):
            total += len(chunk)
            if total > _MAX_HASH_FILE_BYTES:
                return ""
            hasher.update(chunk)
        return hasher.hexdigest()[:16]
    except (OSError, ValueError):
        return ""
    finally:
        os.close(fd)


__all__ = [
    "count_fresh",
    "count_stale",
    "get_file_issues",
    "hash_file",
]
