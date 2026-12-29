"""Shared phase wiring helpers for full language plugins."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from amussis.engine.contracts.issues import Issue
from amussis.languages._framework.base.phase_builders import (
    detector_phase_security,
    detector_phase_signature,
    detector_phase_test_coverage,
    shared_subjective_duplicates_tail,
)
from amussis.languages._framework.base.shared_phases_structural import (
    make_coupling_phase,
    make_structural_phase,
)
from amussis.languages._framework.base.types import DetectorPhase, LangRuntimeContract

PhaseRunner = Callable[
    [Path, LangRuntimeContract],
    tuple[list[Issue], dict[str, int]],
]


def standard_phase_prefix(
    phase_structural: PhaseRunner,
    phase_coupling: PhaseRunner,
) -> list[DetectorPhase]:
    """Return the structural and coupling phases every full plugin opens with."""
    return [
        DetectorPhase(
            "Structural analysis",
            phase_structural,
            detector_ids=("structural", "flat_dirs", "satd"),
        ),
        DetectorPhase(
            "Coupling + cycles + orphaned",
            phase_coupling,
            detector_ids=("single_use", "cycles", "orphaned"),
        ),
    ]


def build_full_plugin_phases(
    phase_structural: PhaseRunner,
    phase_coupling: PhaseRunner,
    *,
    middle_phases: Sequence[DetectorPhase] = (),
) -> list[DetectorPhase]:
    """Assemble the standard full-plugin phase list around custom middle phases."""
    return [
        *standard_phase_prefix(phase_structural, phase_coupling),
        *middle_phases,
        detector_phase_signature(),
        detector_phase_test_coverage(),
        detector_phase_security(),
        *shared_subjective_duplicates_tail(),
    ]


__all__ = [
    "build_full_plugin_phases",
    "make_coupling_phase",
    "make_structural_phase",
    "standard_phase_prefix",
]
