"""DetectorPhase builder helpers for shared framework phases."""

from __future__ import annotations

from functools import partial
from typing import Protocol, cast

from .shared_phases import (
    _detect_security_issues_default,
    phase_boilerplate_duplication,
    phase_dupes,
    phase_security,
    phase_signature,
    phase_subjective_review,
    phase_test_coverage,
)
from .types import DetectorPhase



class _PhaseFactory(Protocol):
    """Callable phase factory carrying its exclusive detector ownership."""

    exclusive_detector: str | None

    def __call__(self) -> DetectorPhase: ...

def _make_detector_phase_factory(
    label: str,
    run_fn,
    *,
    slow: bool = False,
    exclusive_detector: str | None = None,
    detector_ids: tuple[str, ...] = (),
    parallel_safe: bool = False,
) -> _PhaseFactory:
    """Return a phase factory with explicit label/run/slow semantics.

    *exclusive_detector*: if set, the detector module path that this phase owns.
    Language-specific phase files must not import that module directly.
    """
    def factory() -> DetectorPhase:
        return DetectorPhase(
            label,
            run_fn,
            slow=slow,
            detector_ids=detector_ids,
            parallel_safe=parallel_safe,
        )
    typed_factory = cast(_PhaseFactory, factory)
    typed_factory.exclusive_detector = exclusive_detector
    return typed_factory


SHARED_PHASE_FACTORIES = {
    "test_coverage": _make_detector_phase_factory(
        "Test coverage", phase_test_coverage,
        exclusive_detector="amussis.engine.detectors.test_coverage",
        detector_ids=("test_coverage",),
        parallel_safe=True,
    ),
    "security": _make_detector_phase_factory(
        "Security",
        partial(
            phase_security,
            detect_security_issues=_detect_security_issues_default,
        ),
        exclusive_detector="amussis.engine.detectors.security",
        detector_ids=("security",),
        parallel_safe=True,
    ),
    "signature": _make_detector_phase_factory(
        "Signature analysis", phase_signature,
        exclusive_detector="amussis.engine.detectors.signature",
        detector_ids=("signature",),
        parallel_safe=True,
    ),
    "subjective_review": _make_detector_phase_factory(
        "Subjective review", phase_subjective_review,
        detector_ids=("subjective_review",),
    ),
    "duplicates": _make_detector_phase_factory(
        "Duplicates", phase_dupes, slow=True,
        exclusive_detector="amussis.engine.detectors.dupes",
        detector_ids=("dupes",),
        parallel_safe=True,
    ),
    "boilerplate_duplication": _make_detector_phase_factory(
        "Boilerplate duplication", phase_boilerplate_duplication, slow=True,
        exclusive_detector="amussis.engine.detectors.jscpd_adapter",
        detector_ids=("boilerplate_duplication",),
        parallel_safe=True,
    ),
}

EXCLUSIVE_DETECTOR_MODULES: frozenset[str] = frozenset(
    f.exclusive_detector
    for f in SHARED_PHASE_FACTORIES.values()
    if f.exclusive_detector is not None
)


detector_phase_test_coverage = SHARED_PHASE_FACTORIES["test_coverage"]
detector_phase_security = SHARED_PHASE_FACTORIES["security"]
detector_phase_signature = SHARED_PHASE_FACTORIES["signature"]
detector_phase_subjective_review = SHARED_PHASE_FACTORIES["subjective_review"]
detector_phase_duplicates = SHARED_PHASE_FACTORIES["duplicates"]
detector_phase_boilerplate_duplication = SHARED_PHASE_FACTORIES["boilerplate_duplication"]


def shared_subjective_duplicates_tail(
    *,
    pre_duplicates: list[DetectorPhase] | None = None,
) -> list[DetectorPhase]:
    """Shared review tail: subjective review, optional custom phases, then duplicates."""
    phases = [detector_phase_subjective_review()]
    if pre_duplicates:
        phases.extend(pre_duplicates)
    phases.append(detector_phase_boilerplate_duplication())
    phases.append(detector_phase_duplicates())
    return phases


__all__ = [
    "detector_phase_boilerplate_duplication",
    "detector_phase_duplicates",
    "detector_phase_security",
    "detector_phase_signature",
    "detector_phase_subjective_review",
    "detector_phase_test_coverage",
    "EXCLUSIVE_DETECTOR_MODULES",
    "SHARED_PHASE_FACTORIES",
    "shared_subjective_duplicates_tail",
]
