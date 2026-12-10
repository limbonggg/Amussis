"""Public concerns API facade.

Concern internals live in ``amussis.engine._concerns``. This module exposes a
stable surface for app/intelligence callers.
"""

from __future__ import annotations

from amussis.engine._concerns.generators import (
    cleanup_stale_dismissals,
    generate_concerns,
)
from amussis.engine._concerns.types import Concern

__all__ = [
    "Concern",
    "cleanup_stale_dismissals",
    "generate_concerns",
]
