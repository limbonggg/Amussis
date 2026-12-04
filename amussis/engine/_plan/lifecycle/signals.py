"""Normalized boolean signals that drive display-phase derivation."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class LifecycleSignals:
    """Boolean inputs for :func:`derive_display_phase`.

    These ten signals used to be threaded as ten keyword arguments through two
    separate derivations — ``snapshot._derive_display_phase`` and
    ``pipeline._resolve_reconcile_display_phase`` — which is exactly where the
    two drifted apart and why they needed an equivalence test to police them.
    Passing one object makes the shared contract explicit.

    All fields are required booleans except the two that default to ``False``;
    callers must state every signal they have, rather than relying on an
    ordering-dependent default.
    """

    has_initial_review: bool
    has_postflight_assessment: bool
    has_workflow: bool
    has_triage: bool
    has_review_postflight: bool
    has_execution: bool
    fresh_boundary: bool
    prefer_scan: bool
    has_reassessment_blockers: bool = False
    has_promoted_execution: bool = False


__all__ = ["LifecycleSignals"]
