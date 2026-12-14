"""Scoring policies, detector mappings, and shared constants."""

from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Mapping
from typing import Any, Literal

from amussis.base.coercions import coerce_number
from amussis.base.enums import Status, Tier
from amussis.base.registry import DETECTORS, DetectorMeta
from amussis.base.registry import on_detector_registered, on_detector_unregistered
from amussis.base.registry.catalog_entries import DETECTORS as _CATALOG_DETECTORS
from amussis.base.registry.reset_hooks import register_reset_hook
from amussis.base.scoring_constants import (
    CONFIDENCE_WEIGHTS,
    HOLISTIC_MULTIPLIER,
)
from amussis.engine.contracts.issues import is_scoring_excluded_detector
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


_DEFAULT_EXCLUDED_ZONES = frozenset(EXCLUDED_ZONE_VALUES)
SECURITY_EXCLUDED_ZONES = _DEFAULT_EXCLUDED_ZONES
"""Security policy excludes the same zones as every other detector default.

Derived from ``Zone`` (via ``EXCLUDED_ZONE_VALUES``) so a zone rename cannot
leave this literal silently behind.
"""

# Built-in detectors keep their scoring shape here, by name, because their
# catalog metas predate the exported flags; a registered detector instead
# carries file_based/use_loc_weight on its DetectorMeta (generic tools).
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
    """Build baseline scoring policies from DetectorMeta plus policy overrides.

    Sources from the static catalog only, never the live registry: this
    builder also snapshots the reset base, and a cold interpreter may have
    registered plugin detectors before this module first loads -- those
    must not become reset targets (they would resurrect as phantoms
    between a reset and the next load). Runtime registrations reach the
    table through the registration sync instead.
    """
    policies: dict[str, DetectorScoringPolicy] = {}
    for detector, meta in _CATALOG_DETECTORS.items():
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
            file_based=(
                meta.file_based or detector in _FILE_BASED_POLICY_DETECTORS
            ),
            use_loc_weight=(
                meta.use_loc_weight or detector in _LOC_WEIGHT_POLICY_DETECTORS
            ),
            excluded_zones=_EXCLUDED_ZONE_OVERRIDES.get(
                detector,
                _DEFAULT_EXCLUDED_ZONES,
            ),
        )
    return policies


DETECTOR_SCORING_POLICIES: dict[str, DetectorScoringPolicy] = (
    _build_builtin_detector_scoring_policies()
)
# The reset base is catalog-only (see the builder above): a cold
# interpreter may register plugin detectors before this module loads, and
# those runtime entries must never become reset targets. The sync below,
# run once after every derived view exists, backfills their policies.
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

# The subjective pool only ever spends ``SUBJECTIVE_WEIGHT_FRACTION``
# scaled by the share of the configured subjective weight that was actually
# assessed. The remainder renormalizes to the mechanical pool, so reviewing
# one low-weight dimension nudges the headline instead of claiming the full
# 75% budget, and assessing every dimension restores the full fraction.
# The configured total is the sum over the built-in scorecard (DISPLAY_NAMES
# keys); a language overlay that adds dimensions raises the assessed share
# above this base only when its extra dimensions are themselves assessed,
# which keeps an unreviewed custom dimension from diluting a full review.
# Ratcheted against the registry by
# ``test_channel_correctness.test_dc_configured_total_matches_the_registry``:
# if scorecard weights change, this constant must move with them.
SUBJECTIVE_CONFIGURED_WEIGHT_TOTAL = 123.0


def subjective_pool_fraction(assessed_weight: float) -> float:
    """The subjective fraction of the headline (coverage scaling).

    ``0.75 * assessed_weight / total_configured_weight``, clamped to
    ``[0, 0.75]`` so corrupt or overlay-inflated weights can never push the
    subjective pool past its configured budget.
    """
    if assessed_weight <= 0:
        return 0.0
    share = min(1.0, assessed_weight / SUBJECTIVE_CONFIGURED_WEIGHT_TOTAL)
    return SUBJECTIVE_WEIGHT_FRACTION * share

MECHANICAL_DIMENSION_WEIGHTS: dict[str, float] = {
    "file health": 2.0,
    "code quality": 1.0,
    "duplication": 1.0,
    "test health": 1.0,
    "security": 1.0,
}

SUBJECTIVE_CHECKS = 10

FAILURE_STATUSES_BY_MODE: dict[ScoreMode, frozenset[str]] = {
    "lenient": frozenset({Status.OPEN, Status.QUARANTINED, Status.DEFERRED, Status.TRIAGED_OUT}),
    "strict": frozenset(
        {
            Status.OPEN,
            Status.QUARANTINED,
            Status.WONTFIX,
            Status.AUTO_RESOLVED,
            Status.FIXED,
            Status.FALSE_POSITIVE,
            Status.DEFERRED,
            Status.TRIAGED_OUT,
        }
    ),
    "verified_strict": frozenset(
        {
            Status.OPEN,
            Status.QUARANTINED,
            Status.WONTFIX,
            Status.AUTO_RESOLVED,
            Status.FIXED,
            Status.FALSE_POSITIVE,
            Status.DEFERRED,
            Status.TRIAGED_OUT,
        }
    ),
}

ATTESTED_RESOLUTION_STATUSES = frozenset({Status.FIXED, Status.FALSE_POSITIVE})

SCAN_OUT_OF_SCOPE_RESOLUTION_KINDS = frozenset({"scan_out_of_scope"})

VERIFIED_RESOLUTION_KINDS = frozenset(
    {"file_deleted", "zone_policy", "excluded", "scan_absent", "lang_absent"}
)


def is_failure(issue: Mapping[str, Any], mode: ScoreMode) -> bool:
    """Whether an issue counts against the score in this mode.

    Prefer this over testing `FAILURE_STATUSES_BY_MODE` directly: the status
    alone cannot distinguish work the tool verified from a label a record
    carries. Two exemptions are evidence-based:

    * ``auto_resolved`` passes only for a `resolution_kind` the merge
      established directly (file gone, lang absent, zone policy, attested
      exclusion, or a confirmed detector ran over the file and no longer
      reports the finding); an unconfirmed disappearance is charged.
    * ``fixed``/``false_positive`` pass `strict` and `verified_strict`
      only when ``resolution_attestation.scan_verified`` says a scan that
      covered the file confirmed the disposition. Unverified manual
      resolutions are charged by both strict channels.
    """
    status = issue.get("status", Status.OPEN)
    if status not in FAILURE_STATUSES_BY_MODE[mode]:
        return False
    if status in ATTESTED_RESOLUTION_STATUSES:
        return not _scan_corroborated(issue)
    if status == Status.AUTO_RESOLVED:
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
    score_value = coerce_number(score)
    target_value = coerce_number(target)
    if score_value is None or target_value is None:
        return False
    return abs(score_value - target_value) <= max(0.0, tolerance)


# Names whose policy was registered explicitly (callers/tests that own their
# policy object), as opposed to derived from a DetectorMeta by the sync.
_EXPLICIT_POLICY_DETECTORS: set[str] = set()


def register_scoring_policy(policy: DetectorScoringPolicy) -> None:
    """Register a scoring policy explicitly at runtime.

    Generic-plugin detectors no longer need this call: their meta carries the
    scoring facts and the registration sync derives the policy. This door
    remains for callers that own a policy object directly.
    """
    DETECTOR_SCORING_POLICIES[policy.detector] = policy
    _EXPLICIT_POLICY_DETECTORS.add(policy.detector)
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
    _EXPLICIT_POLICY_DETECTORS.discard(detector)
    _rebuild_derived()
    return True


on_detector_unregistered(unregister_scoring_policy)


def _policy_from_meta(detector: str, meta: DetectorMeta) -> DetectorScoringPolicy:
    """Derive the scoring policy for one registered detector."""
    if is_scoring_excluded_detector(detector):
        dimension: str | None = None
        tier: int | None = None
    else:
        dimension = meta.dimension
        tier = meta.tier
    return DetectorScoringPolicy(
        detector=detector,
        dimension=dimension,
        tier=tier,
        file_based=meta.file_based or detector in _FILE_BASED_POLICY_DETECTORS,
        use_loc_weight=(
            meta.use_loc_weight or detector in _LOC_WEIGHT_POLICY_DETECTORS
        ),
        excluded_zones=_EXCLUDED_ZONE_OVERRIDES.get(
            detector, _DEFAULT_EXCLUDED_ZONES
        ),
    )


def _sync_scoring_policies_with_registry() -> None:
    """Reconcile the policy table with the detector registry.

    Registration callback: the framework (L2) registers detectors in
    ``base.registry`` and must not import this L4 table, so the table pulls
    the new meta in from the L4 side -- the mirror of the unregistration
    cascade above. Policies registered explicitly via
    :func:`register_scoring_policy` for names with no detector stay; a name
    present in both keeps its explicit policy.
    """

    changed = False
    for detector, meta in DETECTORS.items():
        if detector in _EXPLICIT_POLICY_DETECTORS:
            continue
        desired = _policy_from_meta(detector, meta)
        if DETECTOR_SCORING_POLICIES.get(detector) != desired:
            DETECTOR_SCORING_POLICIES[detector] = desired
            changed = True
    for detector in tuple(DETECTOR_SCORING_POLICIES):
        if detector not in DETECTORS and detector not in _EXPLICIT_POLICY_DETECTORS:
            del DETECTOR_SCORING_POLICIES[detector]
            changed = True
    if changed:
        _rebuild_derived()


on_detector_registered(_sync_scoring_policies_with_registry)


def reset_registered_scoring_policies() -> None:
    """Reset runtime-added scoring policies to built-in defaults."""
    DETECTOR_SCORING_POLICIES.clear()
    DETECTOR_SCORING_POLICIES.update(_BASE_DETECTOR_SCORING_POLICIES)
    _EXPLICIT_POLICY_DETECTORS.clear()
    _rebuild_derived()


register_reset_hook(reset_registered_scoring_policies)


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


# Cold-path backfill: detectors registered before this module loaded
# (bypassing the cli bootstrap) get their derived policies now.
_sync_scoring_policies_with_registry()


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
    "SUBJECTIVE_CONFIGURED_WEIGHT_TOTAL",
    "SUBJECTIVE_TARGET_MATCH_TOLERANCE",
    "SUBJECTIVE_WEIGHT_FRACTION",
    "subjective_pool_fraction",
    "TIER_WEIGHTS",
    "DetectorScoringPolicy",
    "Dimension",
    "ScoreMode",
    "detector_policy",
    "matches_target_score",
    "register_scoring_policy",
    "unregister_scoring_policy",
]
