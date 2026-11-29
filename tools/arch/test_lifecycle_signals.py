"""Phase-4 equivalence proof for the lifecycle extraction (PLAN-B §5).

The whole point of extracting ``LifecycleSignals`` is that it must not change a
single derivation result.  This exercises all 2^10 signal combinations through
both the new package entry point and the legacy keyword entry point.

Run: python -m pytest tools/arch/test_lifecycle_signals.py -q
"""

from __future__ import annotations

import itertools

import pytest

from amussis.engine._plan.lifecycle import LifecycleSignals, derive_display_phase
from amussis.engine._plan.refresh_lifecycle import (
    derive_display_phase as legacy_derive_display_phase,
)

SIGNAL_FIELDS = (
    "has_initial_review",
    "has_postflight_assessment",
    "has_workflow",
    "has_triage",
    "has_review_postflight",
    "has_execution",
    "fresh_boundary",
    "prefer_scan",
    "has_reassessment_blockers",
    "has_promoted_execution",
)


def test_signal_fields_match_legacy_keywords() -> None:
    """The dataclass must cover exactly the legacy keyword surface."""
    assert set(LifecycleSignals.__dataclass_fields__) == set(SIGNAL_FIELDS)


def test_derive_display_phase_is_equivalent_over_full_signal_space() -> None:
    mismatches = []
    for combination in itertools.product([False, True], repeat=len(SIGNAL_FIELDS)):
        kwargs = dict(zip(SIGNAL_FIELDS, combination, strict=True))
        new = derive_display_phase(LifecycleSignals(**kwargs))
        old = legacy_derive_display_phase(**kwargs)
        if new != old:
            mismatches.append((kwargs, old, new))
    assert not mismatches, f"{len(mismatches)} signal combinations diverged: {mismatches[:3]}"


def test_promoted_execution_outranks_every_other_signal() -> None:
    """Priority chain head: explicit promotion is a user override."""
    everything = {name: True for name in SIGNAL_FIELDS}
    assert derive_display_phase(LifecycleSignals(**everything)) == "execute"


def test_signals_are_immutable() -> None:
    signals = LifecycleSignals(
        has_initial_review=False,
        has_postflight_assessment=False,
        has_workflow=False,
        has_triage=False,
        has_review_postflight=False,
        has_execution=False,
        fresh_boundary=False,
        prefer_scan=False,
    )
    with pytest.raises((AttributeError, TypeError)):
        signals.has_execution = True  # type: ignore[misc]
