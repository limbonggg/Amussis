"""Coverage-record helpers for the shared review phases.

The ``phase_*`` runners in ``shared_phases_review`` delegate here when a
detector cannot fully measure: each helper records exactly one reduced
``DetectorCoverageStatus`` through the canonical
``_record_detector_coverage`` channel, so a missing or refused detector
degrades the score honestly instead of reporting a fabricated result.
"""

from __future__ import annotations

from amussis.base.tool_execution_policy import TOOL_EXECUTION_REFUSED_KIND
from amussis.engine.detectors.test_coverage.degradation import (
    HookDegradationTracker,
)
from amussis.languages._framework.base.shared_phases_helpers import (
    _record_detector_coverage,
)
from amussis.languages._framework.base.types import (
    DetectorCoverageStatus,
    LangRuntimeContract,
)


def _record_dupes_truncation_coverage(
    lang: LangRuntimeContract, truncated_pairs: int
) -> None:
    """Surface cache-cap pair loss as reduced dupes coverage."""
    if truncated_pairs <= 0:
        return
    _record_detector_coverage(
        lang,
        DetectorCoverageStatus(
            detector="dupes",
            status="reduced",
            confidence=0.95,
            summary=(
                f"Duplicates near-pair cache truncated {truncated_pairs} "
                "pair(s) at the 20,000-pair cap; cold and warm scans can "
                "report different duplicate clusters."
            ),
            impact=(
                "Duplicate-cluster evidence is incomplete: pairs beyond "
                "the cache cap are not replayed on warm rescans."
            ),
            remediation=(
                "Raise the workspace's effective pair volume below the cap "
                "(fewer near-duplicate functions) or accept the reduced "
                "coverage; the cap bounds detector-cache size."
            ),
            tool="dupes",
            reason="near_pair_truncation",
        ),
    )


def _record_boilerplate_unavailable(
    lang: LangRuntimeContract, refusal: str | None
) -> None:
    """Record that boilerplate duplication was not measured.

    A consent refusal (``refusal`` set, decided before any spawn by the
    bounded jscpd runner) carries the exact policy remedy under the
    refusal reason; a merely missing or broken tool keeps the generic
    unavailable record. Both are one zero-confidence reduced record.
    """
    refused = refusal is not None
    _record_detector_coverage(
        lang,
        DetectorCoverageStatus(
            detector="boilerplate_duplication",
            status="reduced",
            confidence=0.0,
            summary=(
                "Boilerplate duplication was not measured: jscpd "
                "was refused under --untrusted-project "
                "tool-execution consent."
                if refused
                else "Boilerplate duplication was not measured: jscpd produced "
                "no usable report."
            ),
            impact=(
                "Repeated code blocks in this language are unreported, so "
                "duplication evidence and the duplication score may be "
                "incomplete."
            ),
            remediation=(
                refusal
                if refusal is not None
                else "Verify that jscpd can run on this path and emit its JSON "
                "report, then rerun the scan."
            ),
            tool="jscpd",
            reason=TOOL_EXECUTION_REFUSED_KIND if refused else "jscpd_unavailable",
        ),
    )


def _record_test_coverage_degradation(
    lang: LangRuntimeContract,
    degradation: HookDegradationTracker,
) -> None:
    """Report test-coverage hook degradation through the scan-coverage channel.

    A missing or failing language hook does not make the detector quiet, it makes
    it generic: ``has_testable_logic`` falls back to "everything is testable", so
    the untested count inflates and the score drops with no visible cause. Both
    failure modes are reported once per phase through ``_record_detector_coverage``
    so they reach the existing "Score Integrity" / coverage-warning surfaces.

    A language that simply has no hook is ``absent``, not degraded, and reports
    nothing — that is the intended behaviour for 23 of the 33 languages.
    """
    for lang_name, error in degradation.load_failures.items():
        lookups = degradation.load_failure_counts.get(lang_name, 0)
        lookup_text = f"{lookups} lookup{'s' if lookups != 1 else ''}"
        detail = f" ({error})" if error else ""
        _record_detector_coverage(
            lang,
            DetectorCoverageStatus(
                detector="test_coverage",
                status="reduced",
                confidence=0.5,
                summary=(
                    f"Language hook '{lang_name}' failed to load after {lookup_text}"
                    f"{detail}; generic heuristics treated every production file as "
                    "testable."
                ),
                impact=(
                    "Untested-file counts are inflated and the coverage score is "
                    "lower than the codebase justifies."
                ),
                remediation=(
                    f"Fix the '{lang_name}' language module import error and rerun the scan."
                ),
                tool="",
                reason="hook_load_failed",
            ),
        )

    for hook_name, count in degradation.execution_failure_counts.items():
        files = degradation.execution_failures.get(hook_name, [])
        file_text = f" (first: {', '.join(files)})" if files else ""
        _record_detector_coverage(
            lang,
            DetectorCoverageStatus(
                detector="test_coverage",
                status="reduced",
                confidence=0.6,
                summary=(
                    f"'{hook_name}' hook raised on {count} file"
                    f"{'s' if count != 1 else ''}{file_text}; the generic fallback "
                    "was used instead."
                ),
                impact=(
                    "Affected files were classified without the language-aware hook."
                ),
                remediation=(
                    f"Fix the '{hook_name}' hook in the language module and rerun the scan."
                ),
                tool="",
                reason="hook_execution_failed",
            ),
        )
