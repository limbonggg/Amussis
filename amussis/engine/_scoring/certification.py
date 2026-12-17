"""Certification gate evaluation for state-derived scores and review evidence.

The gate never trusts stored score fields when complete measured detector
evidence exists: it evaluates a deep-copied working state recomputed through
the canonical scoring pipeline, leaving the caller's object untouched.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

from amussis.base.coercions import coerce_mapping, coerce_number, coerce_sequence
from amussis.base.enums import Status
from amussis.base.rounding import display_score
from amussis.engine.assessment_modes import (
    assessment_provenance_label,
    is_verified_review_mode,
)
from amussis.engine.contracts.review_dimensions.keys import normalize_dimension_name
from amussis.engine.contracts.review_dimensions.metadata import (
    default_dimension_keys,
    default_dimension_keys_for_lang,
)
from amussis.engine.contracts.state_reads import (
    preserve_integrity_target,
    scan_metrics_available,
    scan_source,
    work_items_of,
)
from amussis.engine.state_lang import resolve_state_lang

from .certification_evidence import (
    CERTIFICATION_BLOCKER_ORDER,
    _UNAVAILABLE_CODES,
    certification_blocker_remedy,
    coverage_incomplete_details,
    coverage_reduced_entries,
    declared_detectors,
    fallback_scores,
    find_audit_entry,
    make_blocker,
    measured_snapshot_scores,
    ordered_blockers,
    score_confidence_details,
    undeclared_measured_languages,
    unavailable_scores,
)
from .potential_records import build_score_evidence
from .scope_qualification import (
    partial_scope_dimensions,
    whole_document_scope_qualification,
)
from .state_integration import recompute_stats
from .state_integration_denominators import _subjective_pool
from .subjective.core import placeholder_assessment

_QUEUE_BLOCKER_SAMPLE_LIMIT = 10


def _open_queue_item_ids(state: Mapping[str, Any]) -> list[str]:
    """IDs of work items whose status is exactly ``open`` in *state*."""
    items = work_items_of(state) or coerce_mapping(state.get("issues"))
    return sorted(
        str(item_id)
        for item_id, raw_item in items.items()
        if isinstance(raw_item, Mapping) and raw_item.get("status") == Status.OPEN
    )


@dataclass(frozen=True)
class CertificationEvaluation:
    """One certification evaluation over a state and policy."""

    scores: dict[str, float | None]
    state: Mapping[str, Any]
    recomputed: bool
    measured_evidence: bool
    policy: str
    target: float
    warnings: list[str]
    certification: dict[str, Any]
    strict_target: dict[str, Any]

    @property
    def blockers(self) -> list[dict[str, Any]]:
        return list(self.strict_target.get("blockers", []))


def collect_subjective_blockers(
    state: Mapping[str, Any],
    assessments: Mapping[str, Any],
    by_code: dict[str, dict[str, Any]],
) -> None:
    _, allowed = _subjective_pool(cast(Any, state), dict(assessments))
    if allowed:
        expected = sorted(
            {normalize_dimension_name(dim) for dim in allowed} - {""}
        )
    else:
        expected = sorted(
            {
                normalize_dimension_name(dim)
                for dim in default_dimension_keys_for_lang(resolve_state_lang(state))
            }
            - {""}
        )
    if not expected:
        expected = sorted(default_dimension_keys())
    by_dim = {
        normalize_dimension_name(raw_key): payload
        for raw_key, payload in assessments.items()
        if normalize_dimension_name(raw_key)
    }
    raw_audit = state.get("assessment_import_audit")
    audit_entries = [
        entry for entry in coerce_sequence(raw_audit) if isinstance(entry, Mapping)
    ]
    missing: list[str] = []
    unverified: list[str] = []
    provisional: list[str] = []
    stale: list[str] = []
    provenance: dict[str, str] = {}
    for dim in expected:
        payload = by_dim.get(dim)
        if not isinstance(payload, Mapping) or placeholder_assessment(dict(payload)):
            missing.append(dim)
            continue
        entry = find_audit_entry(payload, dim, audit_entries)
        mode = entry.get("mode") if entry is not None else None
        if not is_verified_review_mode(mode):
            unverified.append(dim)
            provenance[dim] = assessment_provenance_label(mode)
        if (
            payload.get("provisional_override") is True
            or (
                entry is not None
                and (
                    entry.get("provisional_override") is True
                    or entry.get("provisional") is True
                    or entry.get("override_used") is True
                    or entry.get("mode") == "manual_override"
                )
            )
        ):
            provisional.append(dim)
        if (
            payload.get("needs_review_refresh") is True
            or bool(payload.get("stale_since"))
        ):
            stale.append(dim)
    expected_count = len(expected)
    if missing:
        by_code["subjective_review_missing"] = make_blocker(
            "subjective_review_missing",
            f"Subjective review missing for {len(missing)} dimension(s).",
            {
                "dimensions": missing,
                "count": len(missing),
                "expected": expected_count,
            },
        )
    if unverified:
        by_code["subjective_review_unverified"] = make_blocker(
            "subjective_review_unverified",
            f"Subjective evidence is unverified for {len(unverified)} dimension(s).",
            {
                "dimensions": unverified,
                "count": len(unverified),
                "expected": expected_count,
                "provenance": dict(sorted(provenance.items())),
            },
        )
    if provisional:
        by_code["subjective_review_provisional"] = make_blocker(
            "subjective_review_provisional",
            f"Provisional subjective evidence is not certified for {len(provisional)} dimension(s).",
            {
                "dimensions": provisional,
                "count": len(provisional),
                "expected": expected_count,
            },
        )
    if stale:
        by_code["subjective_review_stale"] = make_blocker(
            "subjective_review_stale",
            f"Stale subjective evidence needs refresh for {len(stale)} dimension(s).",
            {
                "dimensions": stale,
                "count": len(stale),
                "expected": expected_count,
            },
        )


def evaluate_certification(
    state: Mapping[str, Any],
    *,
    policy: str = "certified",
    target_strict_score: float = 85.0,
    config_warnings: Sequence[str] = (),
) -> CertificationEvaluation:
    """Evaluate the certification gate without mutating *state*."""
    state_map: Mapping[str, Any] = state if isinstance(state, Mapping) else {}
    warnings = [str(item) for item in config_warnings if item]
    target = float(target_strict_score)
    # Queue state is read from the persisted input before the deep-copy
    # recompute below; certification must see what the operator has not
    # drained yet, never a working copy the recompute touched.
    open_queue_ids = (
        _open_queue_item_ids(state_map) if policy == "certified" else []
    )
    source = scan_source(state_map)
    by_code: dict[str, dict[str, Any]] = {}
    if source == "empty":
        by_code["no_scan"] = make_blocker(
            "no_scan",
            "No scan is recorded; certification has no evidence to assess.",
        )
    elif not scan_metrics_available(state_map):
        by_code["scan_metrics_unavailable"] = make_blocker(
            "scan_metrics_unavailable",
            "Scan metrics are unavailable for this state.",
            {"scan_source": source},
        )

    evidence = build_score_evidence(
        coerce_mapping(state_map.get("potentials")),
        declared_detectors(state_map),
    )
    measured_evidence = bool(evidence.get("measured_detectors"))
    effective_state: Mapping[str, Any] = state_map
    recomputed = False
    if measured_evidence:
        try:
            working = copy.deepcopy(dict(state_map))
            working.pop("plan", None)
            # Stored dimension rows are display state, never evidence: the
            # recompute carries a prior-scan row into the aggregate when its
            # dimension was not measured again, and the nothing-measured
            # branch keeps whatever aggregate the file holds. Dropping them
            # makes the gate publish only what the recorded potentials and
            # assessments measure now.
            working["dimension_scores"] = {}
            recompute_stats(
                cast(Any, working),
                subjective_integrity_target=preserve_integrity_target(
                    cast(Any, state_map)
                ),
            )
            recomputed = True
            effective_state = working
            working_evidence = working.get("score_evidence")
            if isinstance(working_evidence, Mapping) and working_evidence:
                evidence = dict(working_evidence)
            else:
                evidence = build_score_evidence(
                    coerce_mapping(working.get("potentials")),
                    declared_detectors(working),
                )
            if coerce_mapping(working.get("dimension_scores")):
                scores = measured_snapshot_scores(working)
            else:
                # The recompute measured nothing (zero-check records, no
                # usable denominator): what it leaves behind is a default,
                # not a measurement.
                scores = unavailable_scores()
        except Exception as exc:  # noqa: BLE001 - gate must never pass on failure
            effective_state = state_map
            recomputed = False
            scores = fallback_scores(state_map)
            by_code["recompute_failed"] = make_blocker(
                "recompute_failed",
                "Score recomputation failed; stored scores are display-only.",
                {"error": f"{type(exc).__name__}: {exc}"},
            )
    else:
        scores = fallback_scores(state_map)
        by_code["no_measured_evidence"] = make_blocker(
            "no_measured_evidence",
            "No complete measured detector evidence is recorded; stored scores are display-only.",
        )

    strict_value = scores.get("strict")
    if strict_value is None:
        by_code["score_unavailable"] = make_blocker(
            "score_unavailable",
            "Strict score is unavailable.",
        )

    coverage = coerce_number(evidence.get("coverage"))
    undeclared_languages = undeclared_measured_languages(evidence)
    if coverage is None or undeclared_languages:
        by_code["coverage_unknown"] = make_blocker(
            "coverage_unknown",
            "Detector coverage is unknown; the scan did not record its declared detector set.",
            {"languages": undeclared_languages} if undeclared_languages else None,
        )
    elif coverage < 1.0:
        by_code["coverage_incomplete"] = make_blocker(
            "coverage_incomplete",
            f"Measured detector coverage is incomplete ({coverage:.0%}).",
            coverage_incomplete_details(evidence),
        )
    incomplete_detectors = sorted(
        {
            str(det)
            for det in coerce_sequence(evidence.get("incomplete_detectors"))
            if det
        }
    )
    if incomplete_detectors:
        by_code["incomplete_detector_evidence"] = make_blocker(
            "incomplete_detector_evidence",
            "Incomplete detector evidence remains in the measurement.",
            {"detectors": incomplete_detectors},
        )
    reduced_entries = coverage_reduced_entries(
        effective_state.get("scan_coverage")
    )
    if reduced_entries:
        by_code["coverage_reduced"] = make_blocker(
            "coverage_reduced",
            "Scan coverage was reduced for one or more detectors.",
            {"languages": reduced_entries},
        )
    confidence_details = score_confidence_details(effective_state)
    if confidence_details is not None:
        by_code["score_confidence_reduced"] = make_blocker(
            "score_confidence_reduced",
            "Score confidence is reduced.",
            confidence_details,
        )
    integrity = coerce_mapping(effective_state.get("scoring_integrity"))
    if integrity.get("degraded") is True:
        raw_unscored = coerce_mapping(integrity.get("unscored_detectors"))
        by_code["scoring_degraded"] = make_blocker(
            "scoring_degraded",
            "Scoring is degraded because one or more denominators were unscored.",
            {
                "reason": str(integrity.get("reason") or ""),
                "unscored_detectors": {
                    str(key): value
                    for key, value in sorted(raw_unscored.items())
                },
            },
        )
    partial_names = sorted(
        name for name in partial_scope_dimensions(effective_state) if name
    )
    qualification = whole_document_scope_qualification(effective_state)
    if qualification is not None or partial_names:
        by_code["partial_scope"] = make_blocker(
            "partial_scope",
            "Score measurement is partial rather than project-wide complete.",
            {"qualification": qualification, "dimensions": partial_names},
        )
    if open_queue_ids:
        open_count = len(open_queue_ids)
        by_code["queue_not_drained"] = make_blocker(
            "queue_not_drained",
            f"Work queue is not drained: {open_count} open item(s) remain.",
            {
                "count": open_count,
                "sample_ids": open_queue_ids[:_QUEUE_BLOCKER_SAMPLE_LIMIT],
            },
        )

    collect_subjective_blockers(
        effective_state,
        coerce_mapping(effective_state.get("subjective_assessments")),
        by_code,
    )
    ordered = ordered_blockers(by_code)
    evidence_certified = not ordered
    if policy == "mechanical-only":
        active_blockers = [
            blocker for blocker in ordered if blocker["category"] != "subjective"
        ]
        advisory = [
            blocker for blocker in ordered if blocker["category"] == "subjective"
        ]
    else:
        active_blockers = list(ordered)
        advisory = []
    current: float | None = None
    if isinstance(strict_value, (int, float)) and not isinstance(strict_value, bool):
        current = display_score(float(strict_value))
    gap = round(target - current, 1) if current is not None else None
    if gap is None:
        state_label = "unavailable"
    elif gap > 0:
        state_label = "below"
    elif gap < 0:
        state_label = "above"
    else:
        state_label = "at"
    if gap is not None and gap > 0:
        active_blockers.append(
            make_blocker(
                "target_not_met",
                f"Strict score {current:.1f} is below target {target:.1f} (+{gap:.1f} needed).",
                {"target": target, "current": current, "gap": gap},
            )
        )
    strict_blockers = list(active_blockers)
    met = (
        current is not None
        and gap is not None
        and gap <= 0
        and not active_blockers
    )
    if policy == "mechanical-only":
        status = "mechanical-only"
    elif met:
        status = "certified"
    elif any(
        blocker["code"] in _UNAVAILABLE_CODES for blocker in active_blockers
    ):
        status = "unavailable"
    else:
        status = "uncertified"
    certified_claim = met and policy != "mechanical-only"
    warning = "; ".join(warnings) if warnings else None
    return CertificationEvaluation(
        scores=scores,
        state=effective_state,
        recomputed=recomputed,
        measured_evidence=measured_evidence,
        policy=policy,
        target=target,
        warnings=warnings,
        certification={
            "status": status,
            "certified": certified_claim,
            "policy": policy,
            "blockers": active_blockers,
            "advisory": advisory,
        },
        strict_target={
            "target": target,
            "current": current,
            "gap": gap,
            "state": state_label,
            "warning": warning,
            "met": met,
            "certified": certified_claim,
            "policy": policy,
            "blockers": strict_blockers,
        },
    )


__all__ = [
    "CERTIFICATION_BLOCKER_ORDER",
    "CertificationEvaluation",
    "certification_blocker_remedy",
    "evaluate_certification",
]
