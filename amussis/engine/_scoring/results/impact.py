"""Detector-to-score impact helpers."""

from __future__ import annotations

from amussis.base.coercions import coerce_mapping, coerce_number
from amussis.engine._scoring.policy.core import (
    DETECTOR_SCORING_POLICIES,
    DIMENSIONS,
    DIMENSIONS_BY_NAME,
    Dimension,
)
from amussis.engine._scoring.results.health import compute_health_score
from amussis.base.rounding import display_score


def compute_score_impact(
    dimension_scores: dict,
    potentials: dict[str, int],
    detector: str,
    issues_to_fix: int,
    *,
    score_key: str = "score",
) -> float:
    """Estimate score improvement from fixing N issues in a detector.

    ``score_key`` selects the scoring channel the estimate is expressed in, so
    a caller that reports a strict percentage can also report a strict delta
    and a strict item count. The whole view must describe that same channel:
    ``dimension_scores`` has to carry the matching per-dimension score key and
    per-detector ``weighted_failures``/``failing`` values, or the delta is
    computed from one mode's weights and applied to another mode's score.

    ``0.0`` is the no-estimate answer and is returned whenever the payload does
    not describe the dimension well enough to divide: no target dimension, no
    potential, no ``weighted_failures``, or no readable ``failing`` count (see
    the guard on the average weight below). Callers must treat it as "no
    estimate", never as "fixing this changes nothing" — a caller that wants to
    distinguish the two should read the payload itself.
    """
    target_dim = None
    for dim in DIMENSIONS:
        if detector in dim.detectors:
            target_dim = dim
            break
    if target_dim is None or target_dim.name not in dimension_scores:
        return 0.0

    potential = potentials.get(detector, 0)
    if potential <= 0:
        return 0.0

    dim_data = dimension_scores[target_dim.name]
    detectors = coerce_mapping(dim_data).get("detectors")
    if not isinstance(detectors, dict):
        return 0.0
    # ``channel_scoring_view`` hands the strict channel a dimension's lenient
    # ``detectors`` when ``strict_detectors`` was never persisted (legacy state,
    # or a carried-forward dimension whose rebuild only covers the lowest one).
    # Strict weighted failures count findings lenient does not, so scoring those
    # weights against the strict ``score`` fabricates a strict delta. Refuse the
    # estimate instead: 0.0 is this function's documented "no estimate" answer,
    # and a caller must never read it as a strict number.
    if score_key == "strict" and not isinstance(
        coerce_mapping(dim_data).get("strict_detectors"), dict
    ):
        return 0.0
    old_score = compute_health_score(dimension_scores, score_key=score_key)

    det_data = detectors.get(detector)
    old_weighted = coerce_number(coerce_mapping(det_data).get("weighted_failures"))
    if old_weighted is None:
        return 0.0

    failing = coerce_number(coerce_mapping(det_data).get("failing"))
    if failing is None or failing <= 0:
        failing = coerce_number(coerce_mapping(det_data).get("count"))
    if failing is None or failing <= 0:
        # No readable failing count means the average weight per failing issue
        # is unknown, and the estimate cannot be built. Substituting ``1.0``
        # made one issue appear to carry *every* weighted failure: a dimension
        # at 40% over 400 checks with ``weighted_failures: 240`` and no
        # ``failing`` reported the whole headroom, "+60.0 pts", for fixing one
        # issue, against a true "+0.2". That is the largest number the UI can
        # print, fabricated from the one field the payload never recorded.
        # Same rule as the partial-entry guard below: report no estimate rather
        # than one built from a payload that does not describe the dimension.
        return 0.0
    # The count is a sample size, so it is truncated the way it always was; a
    # fractional persisted value must not change the weight per issue.
    sample = float(int(failing))
    avg_weight = old_weighted / max(1.0, sample)
    new_weighted = max(0.0, old_weighted - issues_to_fix * avg_weight)

    total_potential = 0.0
    total_new_weighted_failures = 0.0
    for det in target_dim.detectors:
        det_values = detectors.get(det)
        if not det_values:
            continue
        det_potential = coerce_number(coerce_mapping(det_values).get("potential"))
        det_weighted = coerce_number(coerce_mapping(det_values).get("weighted_failures"))
        if det_potential is None or det_weighted is None:
            # A partial entry cannot be scored; report no estimate instead of a
            # delta built from a payload that does not describe the dimension.
            return 0.0
        total_potential += det_potential
        if det == detector:
            total_new_weighted_failures += new_weighted
        else:
            total_new_weighted_failures += det_weighted
    if total_potential <= 0:
        return 0.0

    new_dim_score = (
        max(
            0.0,
            (total_potential - total_new_weighted_failures) / total_potential,
        )
        * 100
    )

    simulated = {name: dict(data) for name, data in dimension_scores.items()}
    simulated[target_dim.name] = {**dim_data, score_key: display_score(new_dim_score)}
    new_score = compute_health_score(simulated, score_key=score_key)
    return round(new_score - old_score, 1)


def get_dimension_for_detector(detector: str) -> Dimension | None:
    """Look up which dimension a detector belongs to."""
    policy = DETECTOR_SCORING_POLICIES.get(detector)
    if not policy or policy.dimension is None:
        return None
    return DIMENSIONS_BY_NAME.get(policy.dimension)


def channel_scoring_view(dimension_scores: dict, *, score_key: str) -> dict:
    """Return *dimension_scores* with each dimension's ``detectors`` set to the
    payload belonging to ``score_key``'s channel.

    :func:`compute_score_impact` reads ``dim_data["detectors"]`` regardless of
    ``score_key``, so a caller asking for a strict delta must hand it a view
    whose detector payloads are the strict ones. Strict weighted failures count
    ``wontfix``/``auto_resolved`` findings that lenient does not, so a view that
    mixes them computes the delta from one channel's weights and applies it to
    the other's score — the exact failure this module's contract forbids.

    Every dimension present in *dimension_scores* stays in the view: dropping a
    legacy dimension would renormalize :func:`compute_health_score`'s pools
    (and could flip the mechanical/subjective split when the dropped dimension
    was the only subjective one), reporting a delta for a score the caller did
    not ask about. A dimension whose ``strict_detectors`` was never persisted
    keeps its lenient ``detectors`` here; :func:`compute_score_impact` refuses
    the strict estimate for such a dimension, so no caller reports a number
    labelled as a strict delta while built from lenient weights. The lenient
    channels keep the same fallback, which cannot mix channels because
    ``score`` *is* the lenient score.
    """
    want_strict = score_key == "strict"
    detectors_key = "strict_detectors" if want_strict else "detectors"
    view: dict[str, dict] = {}
    for name, value in coerce_mapping(dimension_scores).items():
        data = coerce_mapping(value)
        if "score" not in data:
            continue
        detectors = data.get(detectors_key)
        if not isinstance(detectors, dict):
            detectors = coerce_mapping(data.get("detectors"))
        view[name] = {**data, "detectors": detectors}
    return view

__all__ = [
    "channel_scoring_view",
    "compute_score_impact",
    "get_dimension_for_detector",
]

