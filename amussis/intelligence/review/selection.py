"""Content hashing and cache helpers for review."""

from __future__ import annotations

import hashlib
import stat
from pathlib import Path

from amussis.intelligence.review.selection_cache import (
    count_fresh,
    count_stale,
    get_file_issues,
)


_MAX_HASH_FILE_BYTES = 10 * 1024 * 1024
_HASH_CHUNK_BYTES = 64 * 1024


def hash_file(filepath: str) -> str:
    """Return the first 16 hex chars of the file's SHA-256 content hash.

    Only regular files up to ``_MAX_HASH_FILE_BYTES`` are read, streamed in
    chunks: a non-regular path (device, FIFO, directory) or an oversized
    file returns ``""`` without being opened, so ``hash_file("/dev/zero")``
    cannot hang or exhaust memory. Unreadable files (missing, permission
    denied, I/O error) also return ``""``, the same sentinel cache readers
    use for absence: callers must treat the empty string as "content hash
    unavailable", never as a real digest.
    """
    try:
        path = Path(filepath)
        info = path.stat()
    except (OSError, ValueError):
        return ""
    if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_HASH_FILE_BYTES:
        return ""
    hasher = hashlib.sha256()
    total = 0
    try:
        with path.open("rb") as handle:
            while chunk := handle.read(_HASH_CHUNK_BYTES):
                total += len(chunk)
                if total > _MAX_HASH_FILE_BYTES:
                    return ""
                hasher.update(chunk)
    except (OSError, ValueError):
        return ""
    return hasher.hexdigest()[:16]


__all__ = [
    "count_fresh",
    "count_stale",
    "get_file_issues",
    "hash_file",
]
