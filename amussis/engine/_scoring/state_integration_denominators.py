"""Denominator synthesis for score recomputation.

Gives a detector that reported findings without a scan denominator a
pessimistic constant lower-bound denominator of 1 unit, and keeps the
subjective assessment pool the score is computed from. Pure functions of the
findings and state they are handed."""

from __future__ import annotations

import logging
from collections.abc import Set as AbstractSet

from amussis.base.coercions import coerce_mapping
from amussis.engine._scoring.detection import (
    _file_based_failures_by_mode,
    issue_scoring_zone,
)
from amussis.engine._scoring.policy.core import ScoreMode, detector_policy, is_failure
from amussis.engine._scoring.state_integration_dimensions import (
    _detector_payload,
    _subjective_dimension_assessment_key,
)
from amussis.engine.contracts.review_dimensions.keys import normalize_dimension_name
from amussis.engine._scoring.subjective.core import placeholder_assessment
from amussis.engine.contracts.issues import (
    is_scoring_excluded_detector,
    is_scoring_excluded_issue,
)
from amussis.engine.contracts.state_types import StateModel
from amussis.engine.state_lang import resolve_state_lang

logger = logging.getLogger(__name__)

# ``strict``/``verified_strict`` are included so a detector whose only
# counted findings are unverified ``fixed``/``false_positive`` records
# still gets a denominator: those records are exactly the debt the strict
# channels charge, and without a denominator the detector is skipped in
# every channel, so strict read a perfect 100 with no integrity warning.
# The exemptions inside ``is_failure`` still apply, so a scan-corroborated
# resolution (which passes both strict channels) never synthesizes one.
_SYNTHESIS_MODES: tuple[ScoreMode, ...] = (
    "lenient",
    "strict",
    "verified_strict",
)

def _scorecard_dimensions(state: StateModel) -> set[str] | None:
    """The subjective dimensions this language's scorecard defines, if known."""
    lang_name = resolve_state_lang(state)
    if not lang_name:
        return None
    try:
        from amussis.intelligence.review.dimensions.data import (
            load_dimensions_for_lang,
        )

        dims, _, _ = load_dimensions_for_lang(lang_name)
    except (ImportError, AttributeError) as exc:
        logger.warning(
            "Could not load scorecard dimensions for language %r: %s: %s",
            lang_name,
            type(exc).__name__,
            exc,
        )
        return None
    return set(dims) if dims else None

def _subjective_pool(
    state: StateModel,
    assessments: object,
) -> tuple[dict, set[str] | None]:
    """The assessments that may be scored, and the dimensions to render.

    The *score* pool is the assessed dimensions: an unassessed dimension has no
    evidence either way, so it must not be scored at 0. Scoring it capped every
    computed score at the mechanical fraction while the empty-pool branch
    treated the same absence as "nothing to score" — the same findings produced
    100 or 25 depending on whether an unrelated, scoring-excluded potential
    happened to be non-zero.

    Unassessed scorecard dimensions are still *rendered* as placeholders,
    because the review queue derives the dimensions that still need review from
    ``dimension_scores``. ``_materialize_dimension_scores`` gives a placeholder
    zero weight, so rendering one never puts it back in the score.

    The scorecard is also a whitelist: assessment keys arrive from review
    payloads, so a key the language's scorecard does not define is dropped here
    as well as filtered by ``allowed`` — the scoring layer applies ``allowed``
    only to placeholder payloads.
    """
    allowed = _scorecard_dimensions(state)
    if not isinstance(assessments, dict):
        return {}, allowed
    if allowed is None:
        return dict(assessments), None
    return (
        {
            name: payload
            for name, payload in assessments.items()
            if normalize_dimension_name(name) in allowed
        },
        allowed,
    )

def _active_findings_by_detector(issues: dict) -> dict[str, tuple[int, int]]:
    """Count findings that need a denominator and the distinct files they span.

    Returns ``{detector: (finding_count, distinct_file_count)}``.

    A finding is counted when it fails in *any* scored mode. ``strict`` counts
    ``wontfix``, ``auto_resolved`` and unverified
    ``fixed``/``false_positive`` as failures, so keying on
    ``resolved_statuses()`` alone dropped wontfix-only detectors from the
    synthesis entirely: their failures scored nothing and the strict score rose
    as findings were wontfixed. A suppressed finding is counted only when a
    strict channel charges it (suppressed open/wontfix/unverified-fixed
    debt); a scan-corroborated suppressed resolution passes every channel
    and is not counted.

    Scan-only and zone policy use the detector's own population rules: the same
    filters ``detection._file_based_failures_by_mode`` applies to the numerator
    are applied here, so a detector whose findings all live outside the
    measured population or in test/vendor zones
    gets no synthesized denominator instead of a denominator with zero failures
    — a 100% pass rate that diluted its sibling detectors.

    Detectors in ``SCORING_EXCLUDED_DETECTORS`` are skipped: they stay queue
    visible but are deliberately unscored, so a missing denominator for them is
    not a scoring defect and must not be reported as one.
    """
    findings: dict[str, int] = {}
    files: dict[str, set[str]] = {}
    for issue in issues.values():
        detector = issue.get("detector")
        if not isinstance(detector, str) or not detector:
            continue
        if is_scoring_excluded_detector(detector):
            continue
        if is_scoring_excluded_issue(issue):
            continue
        if issue_scoring_zone(issue) in detector_policy(detector).excluded_zones:
            continue
        if not any(is_failure(issue, mode) for mode in _SYNTHESIS_MODES):
            continue
        findings[detector] = findings.get(detector, 0) + 1
        files.setdefault(detector, set()).add(str(issue.get("file", "")))
    return {
        detector: (count, len(files.get(detector, ())))
        for detector, count in findings.items()
    }

def _loc_weight_denominator(detector: str, issues: dict) -> int | None:
    """Gate loc-weighted synthesis on a positive loc-weighted failure.

    The synthesized denominator is the constant lower bound of 1 for every
    detector, loc-weighted ones included. This gate still abstains when every
    counted finding charges zero: the numerator
    (``_file_based_failures_by_mode``) would be zero, and any positive
    denominator could only fabricate a 100% pass rate — the same false perfect
    the zone guard refuses. ``None`` leaves the detector unscored; otherwise
    the constant unit is returned.
    """
    policy = detector_policy(detector)
    mode_failures = _file_based_failures_by_mode(detector, issues, policy)
    if not any(mode_failures[mode][1] > 0 for mode in _SYNTHESIS_MODES):
        return None
    return 1

def _synthesize_denominators(
    merged: dict[str, int],
    issues: dict,
    *,
    eligible_detectors: AbstractSet[str] | None = None,
    active_findings: dict[str, tuple[int, int]] | None = None,
) -> tuple[dict[str, int], dict[str, int]]:
    """Give a detector with findings but no denominator a pessimistic one.

    ``compute_score_bundle`` skips any detector whose potential is ``<= 0``
    (``results/core.py:60-62``), so a detector that reports findings but never
    reports how many checks it ran contributes *nothing* to the score — the
    failure silently disappears and the score rises.

    The substituted denominator is the constant lower bound of **1 unit** for
    every detector class, so the resulting pass rate is a *lower* bound on the
    true one (pessimistic): a detector with counted findings ran at least one
    check, and a fixed 1 can only understate the real checks that ran. The
    numerator is left untouched — confidence weights for check-based and
    file-based detectors, per-file caps for file-based detectors
    (``_file_based_failures_by_mode`` caps each file at ``_FILE_CAP_*``), and
    loc weights for loc-weighted file-based detectors
    (``DetectorScoringPolicy.use_loc_weight``, e.g. ``test_coverage``) all keep
    their existing rules.

    One counted finding therefore keeps ``1 - w``: 0% for high confidence, 30%
    for medium and absent confidence, 70% for low confidence. Additional
    findings can only add weighted failure mass against the fixed denominator,
    so they can never raise the pass rate; it floors at 0% once weighted
    failures reach 1 (a per-file-capped numerator can exceed 1 across files).
    This is deliberately pessimistic: the synthesized score can sit far below a
    real measurement, and for file-based or loc-weighted detectors the numerator
    can exceed the 1-unit denominator and clamp to 0%.

    Loc-weighted detectors still use ``_loc_weight_denominator`` only as a gate:
    when every counted finding charges zero there is no failing evidence to
    divide, and a positive denominator could only fabricate a 100% pass rate, so
    ``None`` abstains and leaves the detector unscored. The synthesized
    denominator itself is still 1.

    A positive pre-synthesis value whose headline is incomplete remains the
    payload denominator for sample computations and is still marked
    synthesized; synthesis replaces only missing or zero denominators.

    "Counted finding" means a finding that fails in lenient, strict, or
    verified-strict mode and sits in a zone the detector scores — the same
    numerator rules the scores themselves use, so a denominator is never
    synthesized from findings that contribute nothing. Detectors in
    ``SCORING_EXCLUDED_DETECTORS`` stay unscored. Either way the detector stops
    scoring a perfect 100 with counted findings (including verified-only debt),
    and the substitution is recorded in ``state["scoring_integrity"]``.
    (``engine.contracts.state_types.ScoringIntegrity`` restates this claim and
    is kept in step with it.)
    """

    synthesized: dict[str, int] = {}
    findings = (
        active_findings
        if active_findings is not None
        else _active_findings_by_detector(issues)
    )
    for detector in findings:
        current = merged.get(detector, 0)
        # Eligibility: only a complete headline record (the caller passes
        # ``eligible_detectors`` from the persisted records) prevents the
        # degraded marking. ``None`` keeps the legacy pure-helper rule —
        # any positive plain-int potential prevents synthesis — so direct
        # callers with integer maps behave exactly as before.
        if current > 0 and (
            eligible_detectors is None or detector in eligible_detectors
        ):
            continue
        policy = detector_policy(detector)
        if (
            policy.use_loc_weight
            and _loc_weight_denominator(detector, issues) is None
        ):
            continue
        if current > 0:
            # Incomplete headline: its value remains the payload denominator
            # for sample computations, but it is not truthful measured
            # evidence, so the detector is still recorded as synthesized
            # (degraded) with the denominator actually in use.
            synthesized[detector] = current
            continue
        merged[detector] = 1
        synthesized[detector] = 1
    return merged, synthesized

def _drop_unmeasured_subjective_dimensions(state: StateModel) -> bool:
    """Stop publishing subjective measurements the state no longer holds.

    The abstain branches below keep the previous scan's ``dimension_scores``
    because this scan measured nothing that could replace them. A subjective
    entry is different: its evidence is the ``subjective_assessments`` payload,
    which can be reset between scans (``--reset-subjective``, or the scan a
    provisional override promised to expire on). Republishing the old number
    reported a measurement the state had retracted, and it masked the reset in
    ``engine._plan.policy.stale.current_unscored_ids``: that reader takes a real
    score from *either* source, so a stale ``dimension_scores`` entry kept the
    dimension out of the review queue forever.

    Only the published row is retracted; the payload keeps its judgment and
    provenance so a later import can measure the dimension again. The aggregate
    is left alone because whatever survives is republished by
    ``_publish_nothing_measured``: aggregating here would count a row before it
    had been re-marked, and aggregating over nothing but placeholder rows claims
    100.
    """
    dimensions = coerce_mapping(state.get("dimension_scores"))
    assessments = coerce_mapping(state.get("subjective_assessments"))
    dropped = False
    for name in list(dimensions):
        data = dimensions[name]
        if not isinstance(data, dict):
            continue
        if "subjective_assessment" not in _detector_payload(data.get("detectors")):
            continue
        payload = assessments.get(
            _subjective_dimension_assessment_key(str(name), data)
        )
        if not placeholder_assessment(payload):
            continue
        del dimensions[name]
        dropped = True
    return dropped


def _scoring_integrity_reason(
    unscored_detectors: dict[str, int],
    incomplete_scopes: dict[str, list[str]],
    merged_before_synthesis: dict[str, int],
    complete_detectors: set[str],
) -> str:
    """Truthful ``scoring_integrity.reason`` for the synthesized detectors.

    Classification follows the synthesis branch, not just key presence: a
    detector with no positive pre-synthesis denominator was synthesized fresh;
    a positive denominator came from a kept incomplete record, a plain legacy
    integer, or a complete headline plus an incomplete sibling. A migrated
    v5 integer is the incomplete case with recorded scope ``"unknown"`` and
    no scan stamp: its provenance is unknown history, not a scan that failed
    to report a denominator.
    """
    if not unscored_detectors:
        return ""
    parts: list[str] = []
    fresh = {
        detector
        for detector in unscored_detectors
        if merged_before_synthesis.get(detector, 0) <= 0
    }
    if fresh:
        parts.append("detector reported findings without a scan denominator")
    kept = set(unscored_detectors) - fresh

    def _migrated(detector: str) -> bool:
        scopes = incomplete_scopes.get(detector)
        return scopes is not None and set(scopes) == {"unknown"}

    mixed_migrated = {
        detector
        for detector in kept
        if detector in complete_detectors
        and detector in incomplete_scopes
        and _migrated(detector)
    }
    mixed_scoped = {
        detector
        for detector in kept
        if detector in complete_detectors
        and detector in incomplete_scopes
        and not _migrated(detector)
    }
    migrated = {
        detector
        for detector in kept
        if detector in incomplete_scopes
        and detector not in complete_detectors
        and _migrated(detector)
    }
    scoped = {
        detector
        for detector in kept
        if detector in incomplete_scopes
        and detector not in complete_detectors
        and not _migrated(detector)
    }
    legacy = {
        detector
        for detector in kept
        if detector not in incomplete_scopes and detector not in complete_detectors
    }
    if mixed_migrated:
        parts.append(
            "detector reported findings with a complete headline and a "
            "migrated incomplete sibling (legacy record, no scan provenance)"
        )
    if mixed_scoped:
        parts.append(
            "detector reported findings with a complete headline and an "
            "incomplete scoped sibling"
        )
    if migrated:
        parts.append(
            "detector reported findings with only an incomplete migrated "
            "denominator (legacy record, no scan provenance)"
        )
    if scoped:
        parts.append(
            "detector reported findings with only an incomplete scoped denominator"
        )
    if legacy:
        parts.append(
            "detector reported findings with only a legacy denominator "
            "(no scan provenance)"
        )
    return "; ".join(parts)
