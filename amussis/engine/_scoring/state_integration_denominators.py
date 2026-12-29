"""Denominator synthesis for score recomputation.

Gives a detector that reported findings without a scan denominator a
conservative one, and keeps the subjective assessment pool the score is
computed from. Pure functions of the findings and state they are handed."""

from __future__ import annotations

import logging
from collections.abc import Set as AbstractSet
from typing import NamedTuple

from amussis.base.coercions import coerce_mapping
from amussis.engine._scoring.detection import (
    _charges_many_files,
    _detail_mapping,
    _file_based_failures_by_mode,
    _iter_scoring_candidates,
    _loc_file_weight,
    issue_scoring_zone,
)
from amussis.engine._scoring.policy.core import (
    DetectorScoringPolicy,
    ScoreMode,
    detector_policy,
    is_failure,
)
from amussis.engine._scoring.state_integration_dimensions import (
    _detector_payload,
    _subjective_dimension_assessment_key,
)
from amussis.engine.contracts.review_dimensions.keys import normalize_dimension_name
from amussis.engine._scoring.subjective.core import placeholder_assessment
from amussis.engine.contracts.issues import is_scoring_excluded_detector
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


class _DetectorCounts(NamedTuple):
    """Counted findings and distinct files carrying them for one detector."""

    findings: int
    files: int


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

    Zone policy is the detector's own: the same ``excluded_zones`` filter that
    ``detection._file_based_failures_by_mode`` applies to the numerator is
    applied here, so a detector whose findings all live in test/vendor zones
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
    """Synthesize a loc-weight denominator, or ``None`` when there is nothing to score.

    The numerator (``_file_based_failures_by_mode``) charges each finding the
    file's loc weight via ``detection._loc_file_weight``. When every counted
    finding charges zero there is no failing evidence to divide, and any
    positive denominator could only fabricate a 100% pass rate: the same false
    perfect the zone guard refuses. ``None`` abstains instead, leaving
    the detector unscored, which is the honest read of findings that
    contribute nothing to the score in either direction.
    """
    policy = detector_policy(detector)
    mode_failures = _file_based_failures_by_mode(detector, issues, policy)
    if not any(mode_failures[mode][1] > 0 for mode in _SYNTHESIS_MODES):
        return None
    weight_by_file: dict[str, float] = {}
    for issue in _iter_scoring_candidates(
        detector, issues, policy.excluded_zones, mode="strict"
    ):
        if not any(is_failure(issue, mode) for mode in _SYNTHESIS_MODES):
            continue
        detail = _detail_mapping(issue)
        weight = _loc_file_weight(detail)
        file_key = str(issue.get("file", ""))
        if _charges_many_files(issue):
            weight_by_file[file_key] = weight_by_file.get(file_key, 0.0) + weight
        else:
            weight_by_file[file_key] = max(
                weight_by_file.get(file_key, 0.0), weight
            )
    return max(1, round(sum(weight_by_file.values())))

def _synthesized_denominator(
    detector: str,
    policy: DetectorScoringPolicy,
    counts: _DetectorCounts,
    issues: dict,
) -> int | None:
    if policy.use_loc_weight:
        return _loc_weight_denominator(detector, issues)
    if policy.file_based:
        return counts.files
    return counts.findings


def _synthesize_detector(
    detector: str,
    current: int,
    counts: _DetectorCounts,
    issues: dict,
    merged: dict[str, int],
    synthesized: dict[str, int],
) -> None:
    policy = detector_policy(detector)
    denominator = _synthesized_denominator(detector, policy, counts, issues)
    if denominator is None:
        return
    if current > 0:
        # Incomplete headline: its value remains the payload denominator
        # for sample computations, but it is not truthful measured
        # evidence, so the detector is still recorded as synthesized
        # (degraded) with the denominator actually in use.
        synthesized[detector] = current
        return
    merged[detector] = denominator
    synthesized[detector] = denominator


def _synthesize_denominators(
    merged: dict[str, int],
    issues: dict,
    *,
    eligible_detectors: AbstractSet[str] | None = None,
    active_findings: dict[str, tuple[int, int]] | None = None,
) -> tuple[dict[str, int], dict[str, int]]:
    """Give a detector with findings but no denominator a conservative one.

    ``compute_score_bundle`` skips any detector whose potential is ``<= 0``
    (``results/core.py:60-62``), so a detector that reports findings but never
    reports how many checks it ran contributes *nothing* to the score — the
    failure silently disappears and the score rises.

    The substituted denominator is a lower bound on the checks that ran, in the
    detector's own unit, which is what makes the reading defensible:

    * check-based detectors: one denominator unit per counted finding. The
      denominator is therefore a lower bound on the checks that ran, so the
      resulting pass rate is a *lower* bound on the true one (pessimistic):
      ``1 - weighted/counted_findings`` can only sit below the real
      ``1 - weighted/checks_ran``, because the checks that ran are never fewer
      than the findings they produced. It is **not**
      generally 0%: the numerator is the confidence-weighted failure sum
      (``_issue_weight``: 1.0 for high, 0.7 for medium and for an absent
      confidence, 0.3 for low), so ``N`` findings of weight ``w`` score
      ``1 - mean(w)`` — 0% only when every finding is high-confidence, 30% at
      the default, 70% for low-confidence findings. This is the same discount
      the numerator gets everywhere else, so the synthesizer must not bypass
      it. The guarantee that holds for every ``w > 0`` is the one that
      matters: the detector can never report a perfect 100 while it has open
      findings. (``_state/schema_types.ScoringIntegrity`` restates this claim
      and is kept in step with it.)
    * file-based detectors (``DetectorScoringPolicy.file_based``): the
      denominator is the number of *distinct files* carrying a counted finding
      — the unit every file-based detector publishes its own potential in (a
      phase reports the files it scanned, not the findings it made) and the
      unit its numerator is capped in (``_file_based_failures_by_mode`` caps
      each file at ``_FILE_CAP_*``). Substituting the raw finding count would
      mix units: it would divide a capped per-file sum by a finding count. The
      rate is therefore a *lower* bound on the true one (pessimistic) and is
      not necessarily 0%.
    * loc-weighted file-based detectors (``DetectorScoringPolicy.use_loc_weight``,
      e.g. ``test_coverage``) are the one class charged in a loc unit: a file
      count divides their loc-weighted numerator, so they use
      ``_loc_weight_denominator`` instead — the sum of each finding-file's real
      loc weight (``detection._loc_file_weight``), the same unit the detector's
      own potential is counted in. No other file-based detector may take that
      branch: none of them weights its numerator by loc, so a loc denominator
      would divide a per-file sum by a file-cost figure and read *optimistic* —
      the one direction this substitution must never move.

    "Counted finding" means a finding that fails in lenient, strict, or
    verified-strict mode and sits in a zone the detector scores — the same
    numerator rules the scores themselves use, so a denominator is never
    synthesized from findings that contribute nothing. Either way the
    detector stops scoring a perfect 100 with counted findings (including
    verified-only debt), and the substitution is recorded in
    ``state["scoring_integrity"]``.
    """

    synthesized: dict[str, int] = {}
    findings = (
        active_findings
        if active_findings is not None
        else _active_findings_by_detector(issues)
    )
    for detector, (finding_count, file_count) in findings.items():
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
        _synthesize_detector(
            detector,
            current,
            _DetectorCounts(finding_count, file_count),
            issues,
            merged,
            synthesized,
        )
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


_INTEGRITY_REASON_CLAUSES: tuple[tuple[str, str], ...] = (
    (
        "mixed_migrated",
        "detector reported findings with a complete headline and a "
        "migrated incomplete sibling (legacy record, no scan provenance)",
    ),
    (
        "mixed_scoped",
        "detector reported findings with a complete headline and an "
        "incomplete scoped sibling",
    ),
    (
        "migrated",
        "detector reported findings with only an incomplete migrated "
        "denominator (legacy record, no scan provenance)",
    ),
    (
        "scoped",
        "detector reported findings with only an incomplete scoped denominator",
    ),
    (
        "legacy",
        "detector reported findings with only a legacy denominator "
        "(no scan provenance)",
    ),
)


def _kept_integrity_category(
    detector: str,
    incomplete_scopes: dict[str, list[str]],
    complete_detectors: set[str],
) -> str | None:
    """Classify a kept detector by the provenance of its denominator."""
    complete = detector in complete_detectors
    if detector in incomplete_scopes:
        scopes = incomplete_scopes.get(detector)
        migrated = scopes is not None and set(scopes) == {"unknown"}
        if complete:
            return "mixed_migrated" if migrated else "mixed_scoped"
        return "migrated" if migrated else "scoped"
    if not complete:
        return "legacy"
    return None


def _kept_integrity_reason_parts(
    kept: set[str],
    incomplete_scopes: dict[str, list[str]],
    complete_detectors: set[str],
) -> list[str]:
    """Reason clauses for kept detectors, in their fixed reporting order."""
    categories: set[str] = set()
    for detector in kept:
        category = _kept_integrity_category(
            detector,
            incomplete_scopes,
            complete_detectors,
        )
        if category is not None:
            categories.add(category)
    return [
        clause
        for category, clause in _INTEGRITY_REASON_CLAUSES
        if category in categories
    ]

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
    parts.extend(
        _kept_integrity_reason_parts(
            kept,
            incomplete_scopes,
            complete_detectors,
        )
    )
    return "; ".join(parts)
