"""Candidate-path lookup shared by import resolver modules."""

from __future__ import annotations

import os
from collections.abc import Iterable


def first_existing_file(candidates: Iterable[str]) -> str | None:
    """Return the first candidate path that is an existing file."""
    for candidate in candidates:
        if os.path.isfile(candidate):
            return candidate
    return None
