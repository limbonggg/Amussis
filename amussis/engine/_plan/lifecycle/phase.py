"""Display-phase derivation over normalized signals.

The derivation is a strict priority chain::

    promoted_execution > initial_review > prefer_scan > assessment > workflow
    > triage > review_postflight > execute > scan

Every branch is driven by exactly one :class:`LifecycleSignals` field, so the
chain below *is* the specification.  Callers are responsible for normalizing
their raw state (queue partitions, persisted mode, triage snapshot) into those
booleans; this function does no I/O and reads no plan or state.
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
from amussis.engine._plan.lifecycle.signals import LifecycleSignals


def _triage_block_phase(signals: LifecycleSignals) -> str:
    if signals.has_workflow:
        return LIFECYCLE_PHASE_WORKFLOW_POSTFLIGHT
    if signals.has_triage:
        return LIFECYCLE_PHASE_TRIAGE_POSTFLIGHT
    return LIFECYCLE_PHASE_REVIEW_POSTFLIGHT


def _postflight_phase(signals: LifecycleSignals) -> str:
    if signals.has_postflight_assessment:
        return LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT
    if signals.has_workflow:
        return LIFECYCLE_PHASE_WORKFLOW_POSTFLIGHT
    if signals.has_triage:
        return LIFECYCLE_PHASE_TRIAGE_POSTFLIGHT
    if signals.has_review_postflight:
        return LIFECYCLE_PHASE_REVIEW_POSTFLIGHT
    if signals.has_execution:
        return LIFECYCLE_PHASE_EXECUTE
    return LIFECYCLE_PHASE_SCAN


def derive_display_phase(signals: LifecycleSignals) -> str:
    """Return the canonical display phase for *signals*.

    Priority order matters: an explicit user promotion outranks every gate, and
    a fresh boundary carrying an initial review outranks the scan request that
    the same boundary scan queued.
    """
    if signals.has_execution and signals.has_promoted_execution:
        return LIFECYCLE_PHASE_EXECUTE
    if signals.fresh_boundary and signals.has_initial_review:
        return LIFECYCLE_PHASE_REVIEW_INITIAL
    if signals.prefer_scan:
        return LIFECYCLE_PHASE_SCAN
    if signals.has_reassessment_blockers:
        return _triage_block_phase(signals)
    return _postflight_phase(signals)


def user_facing_mode(display_phase: str) -> str:
    """Collapse internal display phases into the user-facing mode label."""
    if display_phase == LIFECYCLE_PHASE_EXECUTE:
        return "execute"
    return "plan"


__all__ = ["derive_display_phase", "user_facing_mode"]
