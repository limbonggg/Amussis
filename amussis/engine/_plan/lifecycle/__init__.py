"""Queue lifecycle: display-phase signals and derivation.

Display phase is *never* persisted.  ``plan["refresh_state"]["lifecycle_phase"]``
holds only the coarse mode (``"plan"`` / ``"execute"``); the fine-grained phase
that gates queue rendering is derived on every read from the signals in
:class:`~amussis.engine._plan.lifecycle.signals.LifecycleSignals`.

Persistence and migration of the coarse mode stay in
:mod:`amussis.engine._plan.lifecycle.refresh_markers`.
"""

from __future__ import annotations

from amussis.engine._plan.lifecycle.constants import (
    LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT,
    LIFECYCLE_PHASE_EXECUTE,
    LIFECYCLE_PHASE_REVIEW_INITIAL,
    LIFECYCLE_PHASE_REVIEW_POSTFLIGHT,
    LIFECYCLE_PHASE_SCAN,
    LIFECYCLE_PHASE_TRIAGE_POSTFLIGHT,
    LIFECYCLE_PHASE_WORKFLOW_POSTFLIGHT,
)
from amussis.engine._plan.lifecycle.phase import derive_display_phase, user_facing_mode
from amussis.engine._plan.lifecycle.signals import LifecycleSignals

__all__ = [
    "LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT",
    "LIFECYCLE_PHASE_EXECUTE",
    "LIFECYCLE_PHASE_REVIEW_INITIAL",
    "LIFECYCLE_PHASE_REVIEW_POSTFLIGHT",
    "LIFECYCLE_PHASE_SCAN",
    "LIFECYCLE_PHASE_TRIAGE_POSTFLIGHT",
    "LIFECYCLE_PHASE_WORKFLOW_POSTFLIGHT",
    "LifecycleSignals",
    "derive_display_phase",
    "user_facing_mode",
]
