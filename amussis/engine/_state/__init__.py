"""State persistence, filtering, scoring, and merge internals.

This is the internal implementation of state management. External code
should import the root state doors: ``amussis.state_io`` (schema and
persistence), ``amussis.state_score_snapshot`` or ``amussis.state_scoring``
(scores), and ``amussis.state_ops`` (operations), instead of this package.

``recompute_stats`` is the package's documented cycle-breaking seam: the
scoring implementation lives in ``engine._scoring.state_integration``, whose
import of the state schema would close a cycle at import time, so the import
is deferred to call time here.
"""

from __future__ import annotations

from amussis.engine.contracts.state_types import StateModel


def recompute_stats(
    state: StateModel,
    scan_path: str | None = None,
    *,
    subjective_integrity_target: float | None = None,
) -> None:
    """Recompute derived scores for *state* in place.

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
