"""Score attribution: the score math.

The dimension skeleton the explanation runs on and the arithmetic over it: a
detector's weighted failures into points, the overall-per-point conversion, the
per-dimension score pair, and the movement decomposition into detector,
denominator and overall effects. Pure functions of the maps they are handed."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from amussis.base.coercions import coerce_mapping, coerce_number
from amussis.engine._scoring.policy.core import (
    SCORING_MODES,
    ScoreMode,
    detector_policy,
)
from amussis.engine._scoring.results.core import compute_dimension_scores_by_mode
from amussis.engine._scoring.results.health import (
    compute_health_breakdown,
    compute_health_score,
)
from amussis.engine._scoring.state_integration_denominators import (
    _synthesize_denominators,
)
from amussis.engine.contracts.issues import is_scoring_excluded_detector

_EPSILON = 1e-9


def _channel_dimensions(
    items: dict[str, Mapping[str, Any]],
    potentials: Mapping[str, int],
) -> dict[ScoreMode, dict[str, dict]]:
    """Per-mode mechanical dimension maps, computed once for all three modes.

    Mirrors the two steps ``_update_objective_health`` runs before scoring —
    drop detectors that can never reach a dimension, and give a detector that
    reported findings without a denominator the conservative one — so the
    score pair cannot drift from the persisted score. Subjective rows are
    dropped: their weight is a review import's, not a scan's.
    """
    empty: dict[ScoreMode, dict[str, dict]] = {mode: {} for mode in SCORING_MODES}
    if not potentials:
        return empty
    usable = {
        detector: count
        for detector, count in potentials.items()
        if not is_scoring_excluded_detector(detector)
    }
    if not usable:
        return empty
    synthesized, _unscored = _synthesize_denominators(dict(usable), items)
    if not _has_active_checks(synthesized):
        return empty
    by_mode = compute_dimension_scores_by_mode(items, synthesized)
    return {
        mode: {
            name: row
            for name, row in by_mode[mode].items()
            if not _is_subjective_row(row)
        }
        for mode in SCORING_MODES
    }


def _persisted_dimensions(
    dimensions: object,
    mode: ScoreMode,
) -> dict[str, dict]:
    """Mechanical rows from a persisted ``dimension_scores`` map, or ``{}``.

    The persisted map is the lenient channel: ``objective_score`` is the
    aggregate of its mechanical rows, so only ``mode="lenient"`` can use it as
    a skeleton. Subjective rows are dropped for the same reason
    :func:`_channel_dimensions` drops them — their weight is a review import's,
    not a scan's — and a row that is not a mapping cannot seed anything.
    Unreadable fields inside a kept row are left for the score helpers'
    documented absent defaults, exactly as the aggregate read them.
    """
    if mode != "lenient" or not isinstance(dimensions, Mapping):
        return {}
    rows: dict[str, dict] = {}
    for name, raw in dimensions.items():
        if not isinstance(name, str) or not isinstance(raw, Mapping):
            continue
        row = dict(raw)
        if _is_subjective_row(row):
            continue
        rows[name] = row
    return rows


def _seed_from_persisted(
    persisted: Mapping[str, dict],
    derived: Mapping[str, dict],
) -> dict[str, dict]:
    """Fill the dimensions this scan did not measure from the persisted map.

    A derived row wins where both exist: it carries the per-detector
    decomposition :func:`_movement_effects` needs, and it is the same
    measurement the persisted row records. A persisted-only row is a dimension
    scoring deliberately carried forward; keeping it here gives it its full
    weight in every ``overall_per_point`` share while its identical presence on
    both sides contributes no movement of its own.
    """
    if not persisted:
        return dict(derived)
    seeded = dict(persisted)
    seeded.update(derived)
    return seeded


def _has_active_checks(potentials: Mapping[str, int]) -> bool:
    for detector, count in potentials.items():
        if count <= 0:
            continue
        policy = detector_policy(detector)
        if policy.dimension is not None and policy.tier is not None:
            return True
    return False


def _is_subjective_row(row: object) -> bool:
    return "subjective_assessment" in coerce_mapping(
        coerce_mapping(row).get("detectors")
    )


def _score_pair(
    before_dimensions: Mapping[str, dict],
    after_dimensions: Mapping[str, dict],
    previous_score: float | None = None,
) -> tuple[float, float]:
    """The two endpoints, with the product's "nothing measured" carry rule.

    A scan that measured nothing leaves the persisted score where it was; an
    unscanned state's honest default is 100. Without this, an empty denominator
    map would read as a perfect score and a scan that skipped every detector
    would look like a 30-point jump. The 100 default is only right when nothing
    was ever measured: when the caller knows the score the state carried
    (``previous_score``), that carried value is the honest unmeasured endpoint.
    """
    unscanned = 100.0 if previous_score is None else float(previous_score)
    before = _score_or_none(before_dimensions)
    after = _score_or_none(after_dimensions)
    if before is None:
        return unscanned, (unscanned if after is None else float(after))
    if after is None:
        return float(before), float(before)
    return float(before), float(after)


def _score_or_none(dimensions: Mapping[str, dict]) -> float | None:
    if not dimensions:
        return None
    return compute_health_score(dict(dimensions))


@dataclass(frozen=True)
class _DetectorRow:
    dimension: str
    potential: float
    weighted: float
    checks: float
    pass_rate: float
    detector_count: int


def _float_or_zero(value: float | None) -> float:
    return float(value) if value is not None else 0.0


def _detector_pass_rate(
    meta: Mapping, potential_value: float, weighted_value: float
) -> float:
    pass_rate = coerce_number(meta.get("pass_rate"))
    if pass_rate is not None:
        return float(pass_rate)
    if potential_value > 0:
        return max(0.0, (potential_value - weighted_value) / potential_value)
    return 0.0


def _detector_row(
    name: str,
    meta: Mapping,
    *,
    check_count: float,
    detector_count: int,
) -> _DetectorRow:
    potential_value = _float_or_zero(coerce_number(meta.get("potential")))
    weighted_value = _float_or_zero(coerce_number(meta.get("weighted_failures")))
    return _DetectorRow(
        dimension=name,
        potential=potential_value,
        weighted=weighted_value,
        checks=check_count,
        pass_rate=_detector_pass_rate(meta, potential_value, weighted_value),
        detector_count=detector_count,
    )


def _detector_rows(dimensions: Mapping[str, dict]) -> dict[str, _DetectorRow]:
    rows: dict[str, _DetectorRow] = {}
    for name, dimension in dimensions.items():
        dimension_map = coerce_mapping(dimension)
        checks = coerce_number(dimension_map.get("checks"))
        check_count = float(checks) if checks is not None and checks > 0 else 0.0
        detectors = coerce_mapping(dimension_map.get("detectors"))
        for detector, meta in detectors.items():
            if isinstance(meta, Mapping):
                rows[str(detector)] = _detector_row(
                    str(name),
                    meta,
                    check_count=check_count,
                    detector_count=len(detectors),
                )
    return rows


def _dimension_scores(dimensions: Mapping[str, dict]) -> dict[str, float]:
    scores: dict[str, float] = {}
    for name, dimension in dimensions.items():
        score = coerce_number(coerce_mapping(dimension).get("score"))
        if score is not None:
            scores[str(name)] = float(score)
    return scores


def _overall_per_point(dimensions: Mapping[str, dict]) -> dict[str, float]:
    """Each dimension's marginal share of one overall point."""
    if not dimensions:
        return {}
    breakdown = compute_health_breakdown(dict(dimensions))
    return {
        str(entry.get("name")): float(coerce_number(entry.get("overall_per_point")) or 0.0)
        for entry in breakdown.get("entries", ())
        if isinstance(entry, Mapping)
    }


def _movement_effects(
    before_dimensions: Mapping[str, dict],
    after_dimensions: Mapping[str, dict],
) -> dict[str, float]:
    """Each detector's contribution to the overall score, in points.

    The dimension score is ``100 * mean(pass_rate)`` over its participating
    detectors. Its change is decomposed exactly, per detector, as the
    change in that detector's share of the mean —
    ``after_pass_rate / n_after - before_pass_rate / n_before`` (an absent
    side contributes 0) — so the terms sum to the true dimension delta
    however the participating set moved. The result is projected through
    the dimension's ``overall_per_point``.

    A dimension whose score is clamped at zero absorbs part of its detectors'
    movement; when that happens the dimension's canonical delta is smaller than
    the first-order sum and the movers are scaled down together (never up), so
    an explanation cannot claim points a clamp ate.

    Scaling rule
    ------------
    The projection is through the **before-side** share of each dimension in
    the supplied skeleton. Because the caller seeds that skeleton with the
    persisted mechanical rows, a carried-forward dimension is present on both
    sides with the same row: it adds zero movement and its full weight to every
    share, instead of the remaining dimensions' shares renormalizing upward.
    The pair itself is the caller's persisted pair. With the pool's sample
    weights unchanged between scans, ``sum(effects)`` equals its delta up to
    the 0.1 rounding each row score carries. When a measured dimension's weight
    moved with its sample size, the before-side projection also misses that
    shift, so a mover can differ from its share by more than one point — the
    same drift a full scan already has. No global renormalization is applied
    on top: the movers are already rounded to whole points, and rescaling the
    effects to the published delta exactly would rewrite every full-scan
    payload to a different point split for no explanatory gain.
    """
    before_rows = _detector_rows(before_dimensions)
    after_rows = _detector_rows(after_dimensions)
    before_scores = _dimension_scores(before_dimensions)
    after_scores = _dimension_scores(after_dimensions)

    dimension_points: dict[str, float] = {}
    dimension_of: dict[str, str] = {}
    by_dimension: dict[str, list[str]] = {}
    for detector in set(before_rows) | set(after_rows):
        before = before_rows.get(detector)
        after = after_rows.get(detector)
        dimension = (before or after).dimension  # type: ignore[union-attr]
        share = 0.0
        if after is not None and after.detector_count > 0:
            share += after.pass_rate / after.detector_count
        if before is not None and before.detector_count > 0:
            share -= before.pass_rate / before.detector_count
        dimension_points[detector] = share * 100.0
        dimension_of[detector] = dimension
        by_dimension.setdefault(dimension, []).append(detector)

    _scale_into_canonical_delta(dimension_points, by_dimension, before_scores, after_scores)

    per_point = _overall_per_point(before_dimensions)
    per_point_after = _overall_per_point(after_dimensions)
    return {
        detector: points
        * per_point.get(dimension_of[detector], per_point_after.get(dimension_of[detector], 0.0))
        for detector, points in dimension_points.items()
    }


def _scale_into_canonical_delta(
    dimension_points: dict[str, float],
    by_dimension: Mapping[str, list[str]],
    before_scores: Mapping[str, float],
    after_scores: Mapping[str, float],
) -> None:
    """Shrink first-order attributions to the canonical dimension delta.

    The scaling is only ever applied downward (``|true| < |first-order|``):
    that is the clamp case the correction exists for. A dimension present on
    only one side is a structural change (its weight left or entered the
    pool), which the first-order terms already describe; scaling it toward a
    missing endpoint would be meaningless.
    """
    for dimension, detectors in by_dimension.items():
        if dimension not in before_scores or dimension not in after_scores:
            continue
        raw_sum = sum(dimension_points[detector] for detector in detectors)
        if abs(raw_sum) <= _EPSILON:
            continue
        true_delta = after_scores[dimension] - before_scores[dimension]
        if abs(true_delta) < abs(raw_sum):
            scale = true_delta / raw_sum
            for detector in detectors:
                dimension_points[detector] *= scale
