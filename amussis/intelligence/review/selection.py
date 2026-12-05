"""Content hashing and cache helpers for review."""

from __future__ import annotations

import hashlib
from pathlib import Path

from amussis.intelligence.review.selection_cache import (
    count_fresh,
    count_stale,
    get_file_issues,
)


def hash_file(filepath: str) -> str:
    """Return the first 16 hex chars of the file's SHA-256 content hash.

    Unreadable files (missing, permission denied, I/O error) return ``""``,
    the same sentinel cache readers use for absence: callers must treat the
    empty string as "content hash unavailable", never as a real digest.
    """
    try:
        content = Path(filepath).read_bytes()
        return hashlib.sha256(content).hexdigest()[:16]
    except OSError:
        return ""


__all__ = [
    "count_fresh",
    "count_stale",
    "get_file_issues",
    "hash_file",
]
