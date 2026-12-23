"""Bridge between state persistence and scoring computation.

This module owns the score-recomputation step that runs before state is written.
The dependency direction is: _scoring/state_integration -> _state (reads state),
_scoring/state_integration -> _scoring (calls scoring functions).
State persistence calls this module, never the reverse.

Dimension materialization lives in
:mod:`amussis.engine._scoring.state_integration_dimensions`; denominator
synthesis in :mod:`amussis.engine._scoring.state_integration_denominators`."""

from __future__ import annotations

from typing import Any, cast
from amussis.base.coercions import coerce_mapping, coerce_number
from amussis.base.enums import issue_status_tokens
from amussis.base.rounding import display_score
from amussis.engine._scoring.detection import (
    build_score_evidence,
    complete_detector_ids,
    detector_stats_by_mode,
    incomplete_entry_scopes,
    merge_potentials,
    potential_value,
    scorable_potentials,
)
from amussis.engine._scoring.policy.core import detector_policy
from amussis.engine._scoring.results.core import compute_score_bundle
from amussis.engine._scoring.state_integration_denominators import (
    _active_findings_by_detector as _active_findings_by_detector,
    _drop_unmeasured_subjective_dimensions,
    _loc_weight_denominator as _loc_weight_denominator,
    _scoring_integrity_reason,
    _subjective_pool,
    _synthesize_denominators,
)
from amussis.engine._scoring.state_integration_dimensions import (
    _publish_aggregate_scores,
    _carried_forward_checks as _carried_forward_checks,
    _carried_forward_dimension as _carried_forward_dimension,
    _carried_score as _carried_score,
    _carry_prior_mechanical_dimensions,
    _mark_partial_scope_dimensions,
    _materialize_dimension_scores,
    _measured_subjective_dimensions,
)
from amussis.engine._scoring.subjective.core import placeholder_assessment
from amussis.engine._scoring.state_coverage import (
    publish_scan_coverage_confidence as _publish_scan_coverage_confidence,
)
from amussis.engine._scoring.state_integration_subjective import (
    _apply_subjective_integrity_policy,
    _normalize_integrity_target,
    _subjective_integrity_baseline,
)
from amussis.engine.contracts.issues import is_scoring_excluded_detector
from amussis.engine.contracts.state_reads import (
    scan_metadata_by_lang,
    scan_source,
    work_items_of,
)
from amussis.engine.contracts.state_types import StateModel
from amussis.engine._state.schema import ensure_state_defaults

_EMPTY_COUNTERS = tuple(sorted(issue_status_tokens()))

def _count_issues(issues: dict) -> tuple[dict[str, int], dict[int, dict[str, int]]]:
    """Tally per-status counters and per-tier breakdowns."""
    counters = dict.fromkeys(_EMPTY_COUNTERS, 0)
    tier_stats: dict[int, dict[str, int]] = {}

    for issue in issues.values():
        if issue.get("suppressed"):
            continue
        status = issue["status"]
        tier = issue.get("tier", 3)
        counters[status] = counters.get(status, 0) + 1
        tier_counter = tier_stats.setdefault(tier, dict.fromkeys(_EMPTY_COUNTERS, 0))
        tier_counter[status] = tier_counter.get(status, 0) + 1

    return counters, tier_stats

def _set_perfect_scores(state: StateModel) -> None:
    """Set all score fields to 100 when there is no measurement at all.

    Only honest for a state that was never scanned: ``scan_source`` reports
    ``"empty"`` when there is no scan metadata and no ``last_scan``.  A scanned
    state whose potentials came back empty (``--skip-slow``, an empty repo) has
    *no denominator*, not a clean bill of health, and there is no prior
    dimension to carry either — so it must abstain rather than publish a
    fabricated 100.  Pre-fix such a state kept the previous scan's real
    aggregate; writing 100 made "measured less" raise the headline.
    """
    state["dimension_scores"] = {}
    state["overall_score"] = 100.0
    state["objective_score"] = 100.0
    state["strict_score"] = 100.0
    state["verified_strict_score"] = 100.0

_AGGREGATE_SCORE_KEYS = (
    "overall_score",
    "objective_score",
    "strict_score",
    "verified_strict_score",
)


def _has_stored_aggregate(state: StateModel) -> bool:
    """Whether a non-zero aggregate score is already stored on the document."""
    return any(coerce_number(state.get(key)) for key in _AGGREGATE_SCORE_KEYS)


def _holds_measured_assessment(state: StateModel) -> bool:
    """Whether a stored review assessment is a measurement, not a placeholder."""
    assessments = coerce_mapping(state.get("subjective_assessments"))
    return any(
        not placeholder_assessment(payload) for payload in assessments.values()
    )


def _perfect_score_is_honest(state: StateModel) -> bool:
    """Whether 100 is a measurement rather than a default.

    A state that has never been scanned and holds no tracked work has no
    evidence to contradict 100.  A state that *has* been scanned, holds work
    items, or already carries an aggregate has evidence that 100 would
    overwrite, so the honest answer is the previous aggregate, left untouched -
    not a perfect score that reads as a fresh measurement.
    """
    return (
        scan_source(state) == "empty"
        and not work_items_of(state)
        and not _has_stored_aggregate(state)
    )

def _can_contribute_to_score(detector: str) -> bool:
    """Whether a detector's potential can reach a dimension score.

    ``compute_dimension_scores_by_mode`` only walks detectors that have both a
    dimension and a tier, so a detector without them contributes nothing no
    matter how many checks it reports. The score gate uses the same predicate
    so the set that decides *whether* to compute equals the set that can
    *move* the result.
    """
    policy = detector_policy(detector)
    return policy.dimension is not None and policy.tier is not None

def _coerce_potential(value: object) -> int:
    """Read a persisted detector potential as a non-negative int.

    The value is persisted input, so it can be any JSON value — a legacy
    int, a numeric string, or a two-slot record whose headline ``value``
    is the count. ``potential_value`` is the one reader ``merge_potentials``
    uses on this field, so a non-finite float, a negative or an unreadable
    value reads as absent instead of raising.
    """
    return potential_value(value)

def rebuild_strict_dimension_payload(
    state: StateModel,
    dim_data: dict,
) -> dict | None:
    """Recompute one dimension's strict count and detector stats from findings.

    State written before ``strict_failing``/``strict_detectors`` were persisted
    carries only the lenient channel, and the strict count cannot be derived
    from it: a wontfixed finding fails strict and passes lenient. The focus line
    needs both channels in the same mode, so the strict side is rebuilt from the
    findings themselves.

    The result is only trusted when it reproduces the stored strict score. A
    dimension payload that does not belong to this state (or that was scored
    with inputs this rebuild cannot see) returns ``None`` and the caller keeps
    whatever channel it already has.

    Both the rebuilt score and the stored one are compared under the one
    rounding convention (``base.rounding.display_score``), the same one the
    writer applied when it stored the score. Comparing through plain
    ``round(x, 1)`` defeated the trust check exactly where it matters: a raw
    99.97 and a stored ``round(99.97, 1) == 100.0`` agreed, so the rebuild
    blessed a "perfect" strict score the measurement never reached — and a
    payload honestly stored as 99.9 was refused because the rebuild computed
    100.0 for it. ``display_score`` is idempotent on already-rounded values,
    so every state written under the current convention behaves identically.
    """
    detectors = dim_data.get("detectors")
    if not isinstance(detectors, dict) or not detectors:
        return None
    stored_strict = dim_data.get("strict")
    if isinstance(stored_strict, bool) or not isinstance(stored_strict, (int, float)):
        return None

    # The stored strict score is computed over the full known-open inventory
    # (see ``recompute_stats``), so the rebuild must read the same population
    # or the trust check below refuses every narrowed-scope state.
    issues = work_items_of(state)
    if not issues:
        return None

    rebuilt: dict[str, dict] = {}
    total_failing = 0
    pass_rates: list[float] = []
    for detector, meta in detectors.items():
        if not isinstance(meta, dict):
            continue
        potential = _coerce_potential(meta.get("potential"))
        if potential <= 0:
            continue
        pass_rate, failing, weighted = detector_stats_by_mode(
            detector,
            issues,
            potential,
        )["strict"]
        rebuilt[detector] = {
            "potential": potential,
            "pass_rate": pass_rate,
            "failing": failing,
            "weighted_failures": weighted,
        }
        total_failing += failing
        pass_rates.append(pass_rate)

    if not pass_rates:
        return None
    # The dimension score is the mean of per-detector pass rates, the same
    # formula the writer used; pooling raw units here would refuse every
    # multi-detector dimension whose stored score came from the mean.
    score = display_score((sum(pass_rates) / len(pass_rates)) * 100)
    if score != display_score(float(stored_strict)):
        return None
    return {
        "score": score,
        "failing": total_failing,
        "detectors": rebuilt,
    }

def _reset_scoring_integrity(state: StateModel) -> None:
    """Clear a degradation record left behind by an earlier scan.

    ``_update_objective_health`` returns before it rewrites the record when the
    state carries no potentials (or no usable ones), so without this reset a
    single degraded scan leaves ``degraded: True`` on every later state that has
    no denominators to check — a permanent warning about a scan that is no
    longer being scored.
    """
    state["scoring_integrity"] = {
        "degraded": False,
        "unscored_detectors": {},
        "reason": "",
    }

def _publish_nothing_measured(state: StateModel) -> None:
    """Publish the least-claiming result for a scan that measured nothing.

    In order: retract subjective rows whose assessment no longer holds a
    measurement; re-report prior mechanical dimensions as carried values; a
    state that was never scanned may honestly claim 100; otherwise keep the
    previous aggregate. A still-measured subjective dimension is republished
    alongside the mechanical ones — the objective carry deliberately drops
    subjective rows, and dropping a measurement the store still holds would be
    the same false signal as publishing a retracted one.

    The last case is the only one that leaves a headline without a matching
    breakdown; those dimensions reappear in ``current_unscored_ids``, so the
    score is qualified rather than presented as this scan's measurement.

    ``score_confidence`` is published here because this branch skips
    ``_materialize_dimension_scores``, the other writer: a first all-crash
    scan otherwise persisted ``{}`` (read as full confidence) beside a
    reduced ``scan_coverage``.
    """
    _publish_scan_coverage_confidence(state)
    _drop_unmeasured_subjective_dimensions(state)
    measured = _measured_subjective_dimensions(state)
    carried = _carry_prior_mechanical_dimensions(state)
    if measured:
        dimensions = coerce_mapping(state.get("dimension_scores"))
        dimensions.update(measured)
        state["dimension_scores"] = dimensions
        _publish_aggregate_scores(state, dimensions)
        return
    if carried:
        return
    if _perfect_score_is_honest(state):
        _set_perfect_scores(state)



def _update_objective_health(
    state: StateModel,
    issues: dict,
    *,
    subjective_integrity_target: float | None = None,
) -> None:
    """Compute canonical score tuple from current detector issues/potentials."""
    pots = coerce_mapping(state.get("potentials"))
    # Evidence is read directly from the persisted records on every
    # recompute: measured volume counts complete headlines only, while the
    # dimension payloads below may still carry synthesized/incomplete
    # denominators for sample computations.
    declared_by_lang = {
        lang: entry.get("declared_detectors")
        for lang, entry in scan_metadata_by_lang(state).items()
    }
    evidence = build_score_evidence(pots, declared_by_lang)
    cast(dict[str, Any], state)["score_evidence"] = evidence
    # A measured review with no denominators, no prior rows and no tracked
    # work is still a measurement: score it through the bundle instead of
    # letting the nothing-measured branch claim a perfect 100. Anything with
    # history keeps the documented republish/carry path in charge.
    first_measurement = (
        not coerce_mapping(state.get("dimension_scores"))
        and not work_items_of(state)
        and _holds_measured_assessment(state)
    )
    if not pots:
        _reset_scoring_integrity(state)
        if not first_measurement:
            _publish_nothing_measured(state)
            return

    merged = merge_potentials(pots)
    if not merged:
        _reset_scoring_integrity(state)
        if not first_measurement:
            _publish_nothing_measured(state)
            return

    merged = {
        detector: count
        for detector, count in merged.items()
        if not is_scoring_excluded_detector(detector)
    }

    # Incomplete headlines never certify a clean pass: an incomplete entry
    # (a narrowed first scan, an unconfirmed detector, a legacy wrap)
    # contributes its scoped denominator only while its detector carries
    # counted findings, where synthesis below marks the basis degraded.
    # Clean, it abstains from the vote entirely instead of voting a
    # subtree's perfect pass rate into a project headline — per entry, so
    # a complete headline in one language neither inflates from nor
    # blesses an incomplete sibling in another.
    active_findings = _active_findings_by_detector(issues)
    incomplete_scopes = incomplete_entry_scopes(pots)
    if incomplete_scopes:
        merged = {
            detector: count
            for detector, count in merge_potentials(
                scorable_potentials(
                    pots,
                    detectors_with_findings=set(active_findings),
                )
            ).items()
            if not is_scoring_excluded_detector(detector)
        }

    complete_detectors = complete_detector_ids(pots)
    merged_before_synthesis = dict(merged)
    merged, unscored_detectors = _synthesize_denominators(
        merged,
        issues,
        eligible_detectors=complete_detectors - set(incomplete_scopes),
        active_findings=active_findings,
    )
    evidence["synthesized_detectors"] = sorted(unscored_detectors)
    state["scoring_integrity"] = {
        "degraded": bool(unscored_detectors),
        "unscored_detectors": dict(unscored_detectors),
        "reason": _scoring_integrity_reason(
            unscored_detectors,
            incomplete_scopes,
            merged_before_synthesis,
            complete_detectors,
        ),
    }

    subjective_assessments = state.get("subjective_assessments") or None
    integrity_target = _normalize_integrity_target(subjective_integrity_target)
    integrity_meta = _subjective_integrity_baseline(integrity_target)
    if subjective_assessments and integrity_target is not None:
        subjective_assessments, integrity_meta = _apply_subjective_integrity_policy(
            subjective_assessments,
            target=integrity_target,
        )
    mutable = cast(dict[str, Any], state)
    mutable["subjective_integrity"] = integrity_meta

    has_active_checks = any(
        (count or 0) > 0 and _can_contribute_to_score(detector)
        for detector, count in merged.items()
    )
    scored_assessments, allowed_dimensions = _subjective_pool(
        state,
        subjective_assessments,
    )
    measured_assessments = {
        name: payload
        for name, payload in scored_assessments.items()
        if not placeholder_assessment(payload)
    }
    if not has_active_checks and not measured_assessments:
        _publish_nothing_measured(state)
        return

    bundle = compute_score_bundle(
        issues,
        merged,
        subjective_assessments=scored_assessments,
        allowed_subjective_dimensions=allowed_dimensions,
    )
    _materialize_dimension_scores(state, bundle)
    # Stamp only a genuinely incomplete basis: every incomplete entry --
    # kept for its counted findings or abstained clean -- plus a
    # denominator synthesis inserted. A plain legacy int the synthesis
    # marking also names keeps its measured status — it is not a record
    # whose incompleteness disqualifies it here, and it is not carried by
    # the incomplete set either.
    _mark_partial_scope_dimensions(
        state,
        set(incomplete_scopes)
        | {
            detector
            for detector in unscored_detectors
            if detector not in merged_before_synthesis
        },
        incomplete_scopes,
    )

def recompute_stats(
    state: StateModel,
    scan_path: str | None = None,
    *,
    subjective_integrity_target: float | None = None,
) -> None:
    """Recompute stats and canonical health scores from issues.

    The headline scores the full known-open inventory -- in-scope refreshed
    findings plus out-of-scope carried findings -- never the last scan's
    scope alone. Scope decides which findings a scan *refreshes*, not which
    findings *exist*: filtering the numerator to ``scan_path`` let a narrowed
    re-scan raise the headline artifactually by washing carried debt out of
    the division (measured: strict 86.3 -> 88.8 after scanning four files,
    with 785+ carried findings excluded). ``scan_path`` is kept in the
    signature for call-site compatibility; it no longer filters scoring. The
    in-scope/out-of-scope split remains available to status/scan reporting
    via ``open_scope_breakdown``.
    """
    del scan_path
    ensure_state_defaults(state)
    issues = work_items_of(state)
    counters, tier_stats = _count_issues(issues)
    mutable_stats = cast(dict[str, Any], state)
    mutable_stats["stats"] = {
        "total": sum(counters.values()),
        **counters,
        "by_tier": {
            str(tier): tier_counts for tier, tier_counts in sorted(tier_stats.items())
        },
    }
    _update_objective_health(
        state,
        issues,
        subjective_integrity_target=subjective_integrity_target,
    )

__all__ = [
    "_count_issues",
    "_update_objective_health",
    "rebuild_strict_dimension_payload",
    "recompute_stats",
]
