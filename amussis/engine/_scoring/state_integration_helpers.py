"""Pure helper stages for state-integrated objective scoring."""

from __future__ import annotations

from typing import Any, NamedTuple, cast

from amussis.engine._scoring.detection import (
    build_score_evidence,
    complete_detector_ids,
    detector_stats_by_mode,
    incomplete_entry_scopes,
    merge_potentials,
    potential_value,
    scorable_potentials,
)
from amussis.engine._scoring.state_integration_denominators import (
    _active_findings_by_detector,
    _scoring_integrity_reason,
    _synthesize_denominators,
)
from amussis.engine._scoring.state_integration_subjective import (
    _apply_subjective_integrity_policy,
    _normalize_integrity_target,
    _subjective_integrity_baseline,
)
from amussis.engine.contracts.issues import is_scoring_excluded_detector
from amussis.engine.contracts.state_reads import scan_metadata_by_lang
from amussis.engine.contracts.state_types import ScoringIntegrity, StateModel


def _build_objective_evidence(
    state: StateModel, pots: dict[str, Any]
) -> dict[str, Any]:
    declared_by_lang = {
        lang: entry.get("declared_detectors")
        for lang, entry in scan_metadata_by_lang(state).items()
    }
    evidence = build_score_evidence(pots, declared_by_lang)
    cast(dict[str, Any], state)["score_evidence"] = evidence
    return evidence


class _MergedPotentials(NamedTuple):
    merged: dict[str, int]
    synthesized: list[str]
    integrity: ScoringIntegrity
    partial_scope_ids: set[str]
    incomplete_scopes: dict[str, list[str]]


def _resolve_merged_potentials(
    merged: dict[str, int],
    pots: dict[str, Any],
    issues: dict,
) -> _MergedPotentials:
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
    integrity = _scoring_integrity_entry(
        unscored_detectors,
        incomplete_scopes,
        merged_before_synthesis,
        complete_detectors,
    )
    partial_scope_ids = set(incomplete_scopes) | {
        detector
        for detector in unscored_detectors
        if detector not in merged_before_synthesis
    }
    return _MergedPotentials(
        merged=merged,
        synthesized=sorted(unscored_detectors),
        integrity=integrity,
        partial_scope_ids=partial_scope_ids,
        incomplete_scopes=incomplete_scopes,
    )


def _scoring_integrity_entry(
    unscored_detectors: dict[str, int],
    incomplete_scopes: dict[str, list[str]],
    merged_before_synthesis: dict[str, int],
    complete_detectors: set[str],
) -> ScoringIntegrity:
    return ScoringIntegrity(
        degraded=bool(unscored_detectors),
        unscored_detectors=dict(unscored_detectors),
        reason=_scoring_integrity_reason(
            unscored_detectors,
            incomplete_scopes,
            merged_before_synthesis,
            complete_detectors,
        ),
    )


def _prepare_subjective_integrity(
    state: StateModel, subjective_integrity_target: float | None
) -> tuple[Any, dict[str, object]]:
    subjective_assessments = state.get("subjective_assessments") or None
    integrity_target = _normalize_integrity_target(subjective_integrity_target)
    integrity_meta = _subjective_integrity_baseline(integrity_target)
    if subjective_assessments and integrity_target is not None:
        subjective_assessments, integrity_meta = _apply_subjective_integrity_policy(
            subjective_assessments,
            target=integrity_target,
        )
    return subjective_assessments, integrity_meta


def _rebuilt_strict_detectors(
    detectors: dict[str, Any], issues: dict
) -> tuple[dict[str, dict], int, list[float]]:
    rebuilt: dict[str, dict] = {}
    total_failing = 0
    pass_rates: list[float] = []
    for detector, meta in detectors.items():
        if not isinstance(meta, dict):
            continue
        potential = potential_value(meta.get("potential"))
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
    return rebuilt, total_failing, pass_rates


def _stored_strict_score(dim_data: dict) -> int | float | None:
    stored_strict = dim_data.get("strict")
    if isinstance(stored_strict, bool) or not isinstance(stored_strict, (int, float)):
        return None
    return stored_strict
