"""Engine-internal access to the canonical state doors.

The facade ratchet forbids new ``_plan`` -> ``_state`` private import pairs.
Plan modules that need persisted state shape or state-writing operations read
them through this single adapter instead of reaching into ``_state`` directly.
``StateModel`` is annotation-only here, so its import stays behind
``TYPE_CHECKING`` and does not add a runtime root edge.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from amussis.state_ops import (
    recompute_stats,
    refresh_scan_history_scores,
    work_items_of,
)

if TYPE_CHECKING:
    from amussis.state_io import StateModel

__all__ = [
    "recompute_stats",
    "refresh_scan_history_scores",
    "work_items_of",
]
