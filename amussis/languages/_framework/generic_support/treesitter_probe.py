"""One-time real-import probe for the tree-sitter extras.

The capability report must answer from a real import attempt, never from
``find_spec``: a module can be findable and still fail to import. This module
owns the attempt counter and re-arms it after every registry clear, so a host
that becomes importable after a reset is probed again instead of staying
unknown forever.
"""

from __future__ import annotations

import logging

from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.languages._framework.base import phase_registry
from amussis.languages._framework.registry import state as _registry_state

logger = logging.getLogger(__name__)

_PROBE_ATTEMPTS = 0


def _reset_probe_attempts() -> None:
    """Re-arm the one-time extras probe; runs after every registry clear."""
    global _PROBE_ATTEMPTS
    _PROBE_ATTEMPTS = 0


_registry_state.register_clear_listener(_reset_probe_attempts)


def probe_treesitter_extras() -> tuple[bool, str | None] | None:
    """Probe the real import once per registry epoch; ``None`` when it recorded nothing.

    ``treesitter_extras_state()`` probes on a miss once the package registered
    its probe; when it did not, import the package here (its ``__init__`` runs
    the same real import) so a not-yet-imported host answers from an attempt
    instead of defaulting unknown to absent.
    """
    state = phase_registry.treesitter_extras_state()
    global _PROBE_ATTEMPTS
    if state is None and _PROBE_ATTEMPTS == 0:
        _PROBE_ATTEMPTS += 1
        try:
            import amussis.languages._framework.treesitter as _ts  # noqa: F401
        except (
            ImportError,
            OSError,
            ValueError,
            RuntimeError,
        ) as exc:  # pragma: no cover - degraded host; stays unknown
            log_best_effort_failure(logger, "import treesitter extras probe", exc)
        state = phase_registry.treesitter_extras_state()
    return state


__all__ = ["probe_treesitter_extras"]
