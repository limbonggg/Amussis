"""Detector-to-score impact helpers."""

from __future__ import annotations

from amussis.base.coercions import coerce_mapping, coerce_number
from amussis.engine._scoring.detection import potential_value
from amussis.engine._scoring.policy.core import (
    DETECTOR_SCORING_POLICIES,
    DIMENSIONS,
    DIMENSIONS_BY_NAME,
    Dimension,
)
from amussis.engine._scoring.results.health import compute_health_score
from amussis.base.rounding import display_score


def _target_dimension(detector: str) -> Dimension | None:
    for dim in DIMENSIONS:
        if detector in dim.detectors:
            return dim
    return None


def _channel_detectors(
    dimension_scores: dict, dim_name: str, score_key: str
) -> tuple[dict, dict] | None:
    dim_data = dimension_scores[dim_name]
    data = coerce_mapping(dim_data)
    detectors = data.get("detectors")
    if not isinstance(detectors, dict):
        return None
    if score_key == "strict" and not isinstance(data.get("strict_detectors"), dict):
        return None
    return dim_data, detectors


def _detector_weights(
    detectors: dict, detector: str
) -> tuple[float, float] | None:
    det_data = detectors.get(detector)
    old_weighted = coerce_number(coerce_mapping(det_data).get("weighted_failures"))
    if old_weighted is None:
        return None
    failing = coerce_number(coerce_mapping(det_data).get("failing"))
    if failing is None or failing <= 0:
        failing = coerce_number(coerce_mapping(det_data).get("count"))
    if failing is None or failing <= 0:
        return None
    return old_weighted, failing


def _dimension_pass_rates(
    target_dim: Dimension,
    detectors: dict,
    detector: str,
    new_weighted: float,
) -> list[float] | None:
    pass_rates: list[float] = []
    for det in target_dim.detectors:
        det_values = detectors.get(det)
        if not det_values:
            continue
        det_potential = coerce_number(coerce_mapping(det_values).get("potential"))
        det_weighted = coerce_number(
            coerce_mapping(det_values).get("weighted_failures")
        )
        if det_potential is None or det_weighted is None:
            return None
        if det == detector:
            det_weighted = new_weighted
        if det_potential <= 0:
            continue
        pass_rates.append(max(0.0, (det_potential - det_weighted) / det_potential))
    return pass_rates or None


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

    The verified channel has no persisted detector payload (there is no
    ``verified_detectors`` anywhere), so a ``verified_strict_score`` estimate
    would apply lenient weights to the verified base and overstate the gain.
    It refuses with the same 0.0 no-estimate answer until verified
    detector payloads exist.
    """
    if score_key == "verified_strict_score":
        return 0.0
    target_dim = _target_dimension(detector)
    if target_dim is None or target_dim.name not in dimension_scores:
        return 0.0
    if potential_value(potentials.get(detector)) <= 0:
        return 0.0
    channel = _channel_detectors(dimension_scores, target_dim.name, score_key)
    if channel is None:
        return 0.0
    dim_data, detectors = channel
    # Opt out of the aggregate channel clamp: this simulation
    # deliberately mixes the current channel's score with a hypothetical
    # per-detector improvement, and clamping the simulated aggregate to the
    # channel below would erase the delta when the caller hands lenient
    # weights under a strict key (the mixed-payload case the strict guard
    # exists to refuse upstream, not to hide here).
    old_score = compute_health_score(
        dimension_scores, score_key=score_key, _enforce_channel_ordering=False
    )
    weights = _detector_weights(detectors, detector)
    if weights is None:
        return 0.0
    old_weighted, failing = weights
    sample = float(int(failing))
    avg_weight = old_weighted / max(1.0, sample)
    new_weighted = max(0.0, old_weighted - issues_to_fix * avg_weight)

    # The dimension score is the mean of bounded per-detector pass rates,
    # so the estimate moves that mean — never a pooled raw-unit ratio.
    pass_rates = _dimension_pass_rates(
        target_dim, detectors, detector, new_weighted
    )
    if pass_rates is None:
        return 0.0

    new_dim_score = (sum(pass_rates) / len(pass_rates)) * 100

    simulated = {name: dict(data) for name, data in dimension_scores.items()}
    simulated[target_dim.name] = {**dim_data, score_key: display_score(new_dim_score)}
    new_score = compute_health_score(
        simulated, score_key=score_key, _enforce_channel_ordering=False
    )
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
    channel keeps the same fallback, which cannot mix channels because
    ``score`` *is* the lenient score.

    ``verified_strict_score`` has no persisted detector payload, so this view
    keeps the lenient detectors (there is nothing truer to show) and
    :func:`compute_score_impact` refuses the verified estimate outright
    rather than letting a caller mix lenient weights into it.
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

