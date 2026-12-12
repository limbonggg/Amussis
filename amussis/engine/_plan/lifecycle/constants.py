"""Display-phase constants.

These are SHORT display names used by ``_work_queue/snapshot.py``,
``_work_queue/policy.py``, ``sync/pipeline.py`` and phase-gated rendering.
They are **never persisted**: ``plan["refresh_state"]["lifecycle_phase"]``
holds only the coarse mode (``"plan"`` / ``"execute"``), and the mapping from
legacy fine-grained names to that mode lives in
``engine._plan.lifecycle.refresh_markers._LEGACY_PHASE_TO_MODE``.
"""

from __future__ import annotations

LIFECYCLE_PHASE_REVIEW_INITIAL = "review_initial"
LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT = "assessment"
LIFECYCLE_PHASE_REVIEW_POSTFLIGHT = "review"
LIFECYCLE_PHASE_WORKFLOW_POSTFLIGHT = "workflow"
LIFECYCLE_PHASE_TRIAGE_POSTFLIGHT = "triage"
LIFECYCLE_PHASE_EXECUTE = "execute"
LIFECYCLE_PHASE_SCAN = "scan"

__all__ = [
    "LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT",
    "LIFECYCLE_PHASE_EXECUTE",
    "LIFECYCLE_PHASE_REVIEW_INITIAL",
    "LIFECYCLE_PHASE_REVIEW_POSTFLIGHT",
    "LIFECYCLE_PHASE_SCAN",
    "LIFECYCLE_PHASE_TRIAGE_POSTFLIGHT",
    "LIFECYCLE_PHASE_WORKFLOW_POSTFLIGHT",
]
