"""Scoring policies, detector mappings, and shared constants."""

from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Mapping
from typing import Any, Literal

from amussis.base.enums import Tier
from amussis.base.registry import DETECTORS, on_detector_unregistered
from amussis.base.scoring_constants import (
    CONFIDENCE_WEIGHTS,
    HOLISTIC_MULTIPLIER,
)
from amussis.engine._state.issue_semantics import is_scoring_excluded_detector
from amussis.engine.contracts.zones import EXCLUDED_ZONE_VALUES

ScoreMode = Literal["lenient", "strict", "verified_strict"]
SCORING_MODES: tuple[ScoreMode, ...] = ("lenient", "strict", "verified_strict")


@dataclass(frozen=True)
class Dimension:
    name: str
    tier: int
    detectors: list[str]


@dataclass(frozen=True)
class DetectorScoringPolicy:
    detector: str
    dimension: str | None
    tier: int | None
    file_based: bool = False
    use_loc_weight: bool = False
    excluded_zones: frozenset[str] = frozenset(EXCLUDED_ZONE_VALUES)


SECURITY_EXCLUDED_ZONES = frozenset({"test", "config", "generated", "vendor"})
_DEFAULT_EXCLUDED_ZONES = frozenset(EXCLUDED_ZONE_VALUES)

_FILE_BASED_POLICY_DETECTORS = frozenset(
    {
        "smells",
        "dict_keys",
        "test_coverage",
        "security",
        "concerns",
        "review",
        "nextjs",
        "next_lint",
    }
)
_LOC_WEIGHT_POLICY_DETECTORS = frozenset({"test_coverage"})
_EXCLUDED_ZONE_OVERRIDES: dict[str, frozenset[str]] = {
    "security": SECURITY_EXCLUDED_ZONES,
}

_NON_OBJECTIVE_DETECTORS = frozenset(
    {"review", "concerns", "subjective_review", "subjective_assessment"}
)


def _build_builtin_detector_scoring_policies() -> dict[str, DetectorScoringPolicy]:
    """Build baseline scoring policies from DetectorMeta plus policy overrides."""
    policies: dict[str, DetectorScoringPolicy] = {}
    for detector, meta in DETECTORS.items():
        if is_scoring_excluded_detector(detector):
            dimension: str | None = None
            tier: int | None = None
        else:
            dimension = meta.dimension
            tier = meta.tier

        policies[detector] = DetectorScoringPolicy(
            detector=detector,
            dimension=dimension,
            tier=tier,
            file_based=detector in _FILE_BASED_POLICY_DETECTORS,
            use_loc_weight=detector in _LOC_WEIGHT_POLICY_DETECTORS,
            excluded_zones=_EXCLUDED_ZONE_OVERRIDES.get(
                detector,
                _DEFAULT_EXCLUDED_ZONES,
            ),
        )
    return policies


DETECTOR_SCORING_POLICIES: dict[str, DetectorScoringPolicy] = (
    _build_builtin_detector_scoring_policies()
)
_BASE_DETECTOR_SCORING_POLICIES: dict[str, DetectorScoringPolicy] = dict(
    DETECTOR_SCORING_POLICIES
)

FILE_BASED_DETECTORS = {
    detector
    for detector, policy in DETECTOR_SCORING_POLICIES.items()
    if policy.file_based
}


def _build_dimensions() -> list[Dimension]:
    """Derive dimensions from DETECTOR_SCORING_POLICIES.

    One Dimension per dimension name, with its detectors collected
    automatically. Order follows first-seen in the policies dict.

    A dimension's ``tier`` is the **maximum** tier among its detectors. Tier is
    a priority/severity ranking, so a dimension that contains any tier-4
    detector (e.g. ``Test health``, whose ``test_coverage`` is tier 4) must not
    report itself as tier 2 just because a lower-tier detector happened to be
    registered first -- that made the reported tier depend on registry
    insertion order and hide the dimension's most severe component. Max is also
    stable across reloads and equivalent registries, matching the existing
    ``scorecard_dimensions.collapse_elegance_dimensions`` tier aggregation and
    preserving the value the status table already shows. The per-issue ``tier``
    (set from the issue's own detector) is unaffected.
    """
    dim_tiers: dict[str, int] = {}
    grouped: dict[str, list[str]] = {}
    for detector, policy in DETECTOR_SCORING_POLICIES.items():
        if policy.dimension is None or policy.tier is None:
            continue
        dim_tiers[policy.dimension] = max(
            dim_tiers.get(policy.dimension, policy.tier), policy.tier
        )
        grouped.setdefault(policy.dimension, []).append(detector)
    return [
        Dimension(name=name, tier=tier, detectors=grouped[name])
        for name, tier in dim_tiers.items()
    ]


DIMENSIONS = _build_dimensions()
DIMENSIONS_BY_NAME = {d.name: d for d in DIMENSIONS}

TIER_WEIGHTS = {
    Tier.AUTO_FIX: 1,
    Tier.QUICK_FIX: 2,
    Tier.JUDGMENT: 3,
    Tier.MAJOR_REFACTOR: 4,
}
MIN_SAMPLE = 200
HOLISTIC_POTENTIAL = 10

SUBJECTIVE_WEIGHT_FRACTION = 0.75
MECHANICAL_WEIGHT_FRACTION = 1.0 - SUBJECTIVE_WEIGHT_FRACTION

MECHANICAL_DIMENSION_WEIGHTS: dict[str, float] = {
    "file health": 2.0,
    "code quality": 1.0,
    "duplication": 1.0,
    "test health": 1.0,
    "security": 1.0,
}

SUBJECTIVE_DIMENSION_WEIGHTS: dict[str, float] = {
    "high elegance": 22.0,
    "mid elegance": 22.0,
    "low elegance": 12.0,
    "contracts": 12.0,
    "type safety": 12.0,
    "abstraction fit": 8.0,
    "logic clarity": 6.0,
    "structure nav": 5.0,
    "error consistency": 3.0,
    "naming quality": 2.0,
    "ai generated debt": 1.0,
    "design coherence": 10.0,
}

SUBJECTIVE_CHECKS = 10

FAILURE_STATUSES_BY_MODE: dict[ScoreMode, frozenset[str]] = {
    "lenient": frozenset({"open", "deferred", "triaged_out"}),
    "strict": frozenset({"open", "wontfix", "auto_resolved", "deferred", "triaged_out"}),
    "verified_strict": frozenset(
        {
            "open",
            "wontfix",
            "auto_resolved",
            "fixed",
            "false_positive",
            "deferred",
            "triaged_out",
        }
    ),
}

ATTESTED_RESOLUTION_STATUSES = frozenset({"fixed", "false_positive"})

SCAN_OUT_OF_SCOPE_RESOLUTION_KINDS = frozenset({"scan_out_of_scope"})

VERIFIED_RESOLUTION_KINDS = frozenset({"file_deleted", "zone_policy", "excluded"})


def is_failure(issue: Mapping[str, Any], mode: ScoreMode) -> bool:
    """Whether an issue counts against the score in this mode.

    Prefer this over testing `FAILURE_STATUSES_BY_MODE` directly: the status
    alone cannot distinguish work the tool verified from a label a record
    carries. Two exemptions are evidence-based:

    * ``auto_resolved`` passes only for a `resolution_kind` the merge
      established directly (file gone, zone policy, attested exclusion); a
      finding that merely stopped appearing is charged.
    * ``fixed``/``false_positive`` pass `verified_strict` only when
      ``resolution_attestation.scan_verified`` says a scan that covered the
      file confirmed the disposition. Unverified manual resolutions are what
      this channel exists to surface.
    """
    status = issue.get("status", "open")
    if status not in FAILURE_STATUSES_BY_MODE[mode]:
        return False
    if status in ATTESTED_RESOLUTION_STATUSES:
        return not _scan_corroborated(issue)
    if status == "auto_resolved":
        return issue.get("resolution_kind") not in VERIFIED_RESOLUTION_KINDS
    return True


def _scan_corroborated(issue: Mapping[str, Any]) -> bool:
    """Whether a scan that covered the finding's file confirmed the disposition.

    ``scan_verified`` is the flag the merge sets only after a confirmed
    detector ran over the file and did not re-report the finding. The one
    record shape that can carry it without that evidence is the narrowed-scan
    stamp, which the merge now writes as ``scan_out_of_scope`` instead (older
    state is repaired on its next merge); refusing the pair here closes the
    hole without waiting for that repair.
    """
    if issue.get("resolution_kind") in SCAN_OUT_OF_SCOPE_RESOLUTION_KINDS:
        return False
    attestation = issue.get("resolution_attestation")
    if not isinstance(attestation, Mapping):
        return False
    return attestation.get("scan_verified") is True


SUBJECTIVE_TARGET_MATCH_TOLERANCE = 0.05


def matches_target_score(
    score: object,
    target: object,
    *,
    tolerance: float = SUBJECTIVE_TARGET_MATCH_TOLERANCE,
) -> bool:
    """Return True when score is within tolerance of target."""
    try:
        score_value = float(score)
        target_value = float(target)
        tolerance_value = max(0.0, float(tolerance))
    except (TypeError, ValueError):
        return False
    return abs(score_value - target_value) <= tolerance_value


def register_scoring_policy(policy: DetectorScoringPolicy) -> None:
    """Register a scoring policy at runtime (used by generic plugins)."""
    DETECTOR_SCORING_POLICIES[policy.detector] = policy
    _rebuild_derived()


def unregister_scoring_policy(detector: str) -> bool:
    """Remove one runtime scoring policy and refresh the derived views.

    Returns True when a policy was removed. Public for the case
    ``unregister_detector`` cannot cover: a policy registered for a detector
    that was never registered.

    This is also the cascade hook wired below, so removing a detector drops its
    policy together with the DIMENSIONS / DIMENSIONS_BY_NAME /
    FILE_BASED_DETECTORS views derived from it.
    """
    if DETECTOR_SCORING_POLICIES.pop(detector, None) is None:
        return False
    _rebuild_derived()
    return True


on_detector_unregistered(unregister_scoring_policy)


def reset_registered_scoring_policies() -> None:
    """Reset runtime-added scoring policies to built-in defaults."""
    DETECTOR_SCORING_POLICIES.clear()
    DETECTOR_SCORING_POLICIES.update(_BASE_DETECTOR_SCORING_POLICIES)
    _rebuild_derived()


def _rebuild_derived() -> None:
    """Rebuild DIMENSIONS, DIMENSIONS_BY_NAME, FILE_BASED_DETECTORS from current state.

    Mutates existing objects in-place so that all references (including imports
    that bound the original objects) see the updates.
    """
    new_dims = _build_dimensions()
    DIMENSIONS.clear()
    DIMENSIONS.extend(new_dims)
    DIMENSIONS_BY_NAME.clear()
    DIMENSIONS_BY_NAME.update({d.name: d for d in DIMENSIONS})
    FILE_BASED_DETECTORS.clear()
    FILE_BASED_DETECTORS.update(
        det for det, pol in DETECTOR_SCORING_POLICIES.items() if pol.file_based
    )


def detector_policy(detector: str) -> DetectorScoringPolicy:
    """Get scoring policy for a detector, with a safe default fallback."""
    return DETECTOR_SCORING_POLICIES.get(
        detector,
        DetectorScoringPolicy(detector=detector, dimension=None, tier=None),
    )


__all__ = [
    "CONFIDENCE_WEIGHTS",
    "ATTESTED_RESOLUTION_STATUSES",
    "DETECTOR_SCORING_POLICIES",
    "DIMENSIONS",
    "DIMENSIONS_BY_NAME",
    "FAILURE_STATUSES_BY_MODE",
    "SCAN_OUT_OF_SCOPE_RESOLUTION_KINDS",
    "VERIFIED_RESOLUTION_KINDS",
    "is_failure",
    "FILE_BASED_DETECTORS",
    "HOLISTIC_MULTIPLIER",
    "HOLISTIC_POTENTIAL",
    "MECHANICAL_DIMENSION_WEIGHTS",
    "MECHANICAL_WEIGHT_FRACTION",
    "MIN_SAMPLE",
    "SCORING_MODES",
    "SECURITY_EXCLUDED_ZONES",
    "SUBJECTIVE_CHECKS",
    "SUBJECTIVE_DIMENSION_WEIGHTS",
    "SUBJECTIVE_TARGET_MATCH_TOLERANCE",
    "SUBJECTIVE_WEIGHT_FRACTION",
    "TIER_WEIGHTS",
    "DetectorScoringPolicy",
    "Dimension",
    "ScoreMode",
    "detector_policy",
    "matches_target_score",
    "register_scoring_policy",
    "reset_registered_scoring_policies",
    "unregister_scoring_policy",
]
