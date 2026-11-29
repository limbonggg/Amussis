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

    def as_kwargs(self) -> dict[str, bool]:
        """Return the legacy keyword form accepted by ``refresh_lifecycle``."""
        return {
            "has_initial_review": self.has_initial_review,
            "has_postflight_assessment": self.has_postflight_assessment,
            "has_workflow": self.has_workflow,
            "has_triage": self.has_triage,
            "has_review_postflight": self.has_review_postflight,
            "has_execution": self.has_execution,
            "fresh_boundary": self.fresh_boundary,
            "prefer_scan": self.prefer_scan,
            "has_reassessment_blockers": self.has_reassessment_blockers,
            "has_promoted_execution": self.has_promoted_execution,
        }


__all__ = ["LifecycleSignals"]
