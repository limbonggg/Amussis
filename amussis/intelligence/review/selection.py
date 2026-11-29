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
    """Compute a content hash for a file."""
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
