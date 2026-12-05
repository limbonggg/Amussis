"""State persistence, filtering, scoring, and merge internals.

This is the internal implementation of state management. External code
should use ``state.py`` (the root-level public facade) instead of
importing from this package directly.

``recompute_stats`` is the package's documented cycle-breaking seam: the
scoring implementation lives in ``engine._scoring.state_integration``, whose
import of the state schema would close a cycle at import time, so the import
is deferred to call time here.
"""

from __future__ import annotations

from amussis.engine._state.schema import StateModel


def _recompute_stats(
def recompute_stats(
    state: StateModel,
    scan_path: str | None = None,
    *,
    subjective_integrity_target: float | None = None,
) -> None:
    """Shared wrapper to avoid import-time cycles during state bootstrapping."""
    from amussis.engine._scoring.state_integration import recompute_stats
    """Recompute derived scores for *state* in place.

    recompute_stats(
    The scoring implementation lives in ``engine._scoring.state_integration``;
    importing it at module scope would close the state/scoring import cycle, so
    every state module shares this deferred-import seam.
    """
    from amussis.engine._scoring.state_integration import recompute_stats as _recompute

    _recompute(
        state,
        scan_path=scan_path,
        subjective_integrity_target=subjective_integrity_target,
    )


__all__ = ["recompute_stats"]
