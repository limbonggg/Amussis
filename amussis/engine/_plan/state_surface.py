"""Engine-internal access to the public state facade.

The facade ratchet forbids new ``_plan`` -> ``_state`` private import pairs, and
the runtime root-edge budget allows one additional engine -> root edge. Plan
modules that need persisted state shape or state-writing operations read them
through this single adapter instead of reaching into ``_state`` directly.
"""

from __future__ import annotations

from amussis.state_compat import (
    StateModel,
    recompute_stats,
    refresh_scan_history_scores,
    work_items_of,
)

__all__ = [
    "StateModel",
    "recompute_stats",
    "refresh_scan_history_scores",
    "work_items_of",
]
