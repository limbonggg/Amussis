"""Health score aggregation helpers."""

from __future__ import annotations

from typing import NotRequired, TypedDict, overload

from amussis.base.rounding import display_score
from amussis.engine._scoring.policy.core import subjective_pool_fraction
from amussis.engine._scoring.results.health_rows import (  # noqa: F401
    _DimensionRow,
    _categorize_dimension_row,
    _dimension_checks,
)


class HealthBreakdownEntry(TypedDict):
    """Per-dimension contribution row used in score transparency output."""

    name: str
    pool: str
    score: float
    checks: float | None
    sample_factor: float | None
    configured_weight: float
    effective_weight: float
    pool_share: float
    overall_per_point: float
    overall_contribution: float
    overall_drag: float
    carried_forward: bool
    partial_scope: bool
    status: NotRequired[str]


class HealthBreakdown(TypedDict):
    """Typed shape returned by ``compute_health_breakdown``."""

    overall_score: float
    mechanical_fraction: float
    subjective_fraction: float
    mechanical_avg: float
    subjective_avg: float | None
    entries: list[HealthBreakdownEntry]


def _empty_health_breakdown() -> HealthBreakdown:
    return {
        "overall_score": 100.0,
        "mechanical_fraction": 1.0,
        "subjective_fraction": 0.0,
        "mechanical_avg": 100.0,
        "subjective_avg": None,
        "entries": [],
    }


@overload
def _pool_average(
    weighted_sum: float, total_weight: float, *, empty_default: float
) -> float: ...


@overload
def _pool_average(
    weighted_sum: float, total_weight: float, *, empty_default: None
) -> float | None: ...


def _pool_average(
    weighted_sum: float, total_weight: float, *, empty_default: float | None
) -> float | None:
    if total_weight <= 0:
        return empty_default
    return weighted_sum / total_weight


def _pool_fractions(
    mechanical_weight: float,
    subjective_avg: float | None,
    *,
    assessed_subjective_weight: float = 0.0,
) -> tuple[float, float]:
    """Pool shares of the headline under coverage scaling.

    The subjective pool spends ``SUBJECTIVE_WEIGHT_FRACTION`` scaled by the
    assessed share of the configured subjective weight
    (:func:`subjective_pool_fraction`); the remainder renormalizes to the
    mechanical pool. With no assessed weight there is no subjective pool
    (100% mechanical), and with no mechanical weight it is 100% subjective.
    Assessing every configured dimension restores the full 25/75 split.
    """
    if subjective_avg is None or assessed_subjective_weight <= 0:
        return 1.0, 0.0
    if mechanical_weight == 0:
        return 0.0, 1.0
    subjective_fraction = subjective_pool_fraction(
        assessed_subjective_weight
    )
    return 1.0 - subjective_fraction, subjective_fraction


def _channel_ceiling(
    dimension_scores: dict,
    *,
    score_key: str,
) -> float | None:
    """The aggregate a stricter channel may not exceed, or ``None``.

    ``verified_strict_score`` is capped by the ``strict`` aggregate and
    ``strict`` by the lenient (``score``) aggregate. The cap is computed
    over the same dimension set with the same weights — only the channel
    key differs — so per-dimension nesting (plus the missing-key ladder)
    already orders readable payloads; the cap only bites where a
    present-but-corrupt field resolved to the per-field 0.0 in the channel
    below while a higher channel kept a readable value, which would
    otherwise invert the tuple. ``score`` itself has no
    channel below it and is never capped.
    """
    if score_key == "verified_strict_score":
        below_key = "strict"
    elif score_key == "strict":
        below_key = "score"
    else:
        return None
    return compute_health_score(dimension_scores, score_key=below_key)


def _overall_health_score(
    mechanical_avg: float,
    subjective_avg: float | None,
    *,
    mechanical_fraction: float,
    subjective_fraction: float,
) -> float:
    if subjective_avg is None:
        return display_score(mechanical_avg)
    if mechanical_fraction == 0.0:
        return display_score(subjective_avg)
    return display_score(
        mechanical_avg * mechanical_fraction + subjective_avg * subjective_fraction
    )


def _breakdown_entry(
    row: _DimensionRow,
    *,
    pool: str,
    total_weight: float,
    pool_fraction: float,
) -> HealthBreakdownEntry:
    pool_share = float(row["effective_weight"]) / total_weight if total_weight > 0 else 0.0
    per_point = pool_fraction * pool_share
    score = float(row["score"])
    raw_checks = row.get("checks")
    checks = (
        float(raw_checks)
        if isinstance(raw_checks, int | float) and not isinstance(raw_checks, bool)
        else None
    )
    raw_sample = row.get("sample_factor")
    sample_factor = (
        float(raw_sample)
        if isinstance(raw_sample, int | float) and not isinstance(raw_sample, bool)
        else None
    )
    entry: HealthBreakdownEntry = {
        "name": str(row["name"]),
        "pool": pool,
        "score": score,
        "checks": checks,
        "sample_factor": sample_factor,
        "configured_weight": float(row["configured_weight"]),
        "effective_weight": float(row["effective_weight"]),
        "pool_share": pool_share,
        "overall_per_point": per_point,
        "overall_contribution": per_point * score,
        "overall_drag": per_point * (100.0 - score),
        "carried_forward": bool(row.get("carried_forward", False)),
        "partial_scope": bool(row.get("partial_scope", False)),
    }
    status = row.get("status")
    if status is not None:
        entry["status"] = status
    return entry


def _breakdown_entries(
    mechanical_rows: list[_DimensionRow],
    subjective_rows: list[_DimensionRow],
    *,
    mechanical_weight: float,
    subjective_weight: float,
    mechanical_fraction: float,
    subjective_fraction: float,
) -> list[HealthBreakdownEntry]:
    entries: list[HealthBreakdownEntry] = []
    for row in mechanical_rows:
        entries.append(
            _breakdown_entry(
                row,
                pool="mechanical",
                total_weight=mechanical_weight,
                pool_fraction=mechanical_fraction,
            )
        )
    for row in subjective_rows:
        entries.append(
            _breakdown_entry(
                row,
                pool="subjective",
                total_weight=subjective_weight,
                pool_fraction=subjective_fraction,
            )
        )
    return entries


def compute_health_breakdown(
    dimension_scores: dict,
    *,
    score_key: str = "score",
    _enforce_channel_ordering: bool = True,
) -> HealthBreakdown:
    """Return pool averages and weighted contribution breakdown for score transparency.

    ``_enforce_channel_ordering`` clamps a stricter channel's aggregate to
    the channel below it. Score-impact simulation opts out:
    it deliberately builds a mixed payload (one channel's score, another's
    hypothetical improvement) whose delta must stay visible, and clamping
    there would erase the very channel distinction the estimate reports.
    """
    if not dimension_scores:
        return _empty_health_breakdown()

    mech_sum = 0.0
    mech_weight = 0.0
    subj_sum = 0.0
    subj_weight = 0.0
    mechanical_rows: list[_DimensionRow] = []
    subjective_rows: list[_DimensionRow] = []

    for name, data in dimension_scores.items():
        if not isinstance(data, dict):
            continue
        pool, row = _categorize_dimension_row(
            name,
            data,
            score_key=score_key,
            enforce_channel_ordering=_enforce_channel_ordering,
        )
        score = float(row["score"])
        effective = float(row["effective_weight"])
        if pool == "subjective":
            subj_sum += score * effective
            subj_weight += effective
            subjective_rows.append(row)
            continue

        mech_sum += score * effective
        mech_weight += effective
        mechanical_rows.append(row)

    mech_avg = _pool_average(mech_sum, mech_weight, empty_default=100.0)
    subj_avg = _pool_average(subj_sum, subj_weight, empty_default=None)
    mechanical_fraction, subjective_fraction = _pool_fractions(
        mech_weight,
        subj_avg,
        assessed_subjective_weight=subj_weight,
    )
    overall_score = _overall_health_score(
        mech_avg,
        subj_avg,
        mechanical_fraction=mechanical_fraction,
        subjective_fraction=subjective_fraction,
    )
    if _enforce_channel_ordering:
        ceiling = _channel_ceiling(dimension_scores, score_key=score_key)
        if ceiling is not None and overall_score > ceiling:
            overall_score = ceiling
    entries = _breakdown_entries(
        mechanical_rows,
        subjective_rows,
        mechanical_weight=mech_weight,
        subjective_weight=subj_weight,
        mechanical_fraction=mechanical_fraction,
        subjective_fraction=subjective_fraction,
    )

    return {
        "overall_score": overall_score,
        "mechanical_fraction": mechanical_fraction,
        "subjective_fraction": subjective_fraction,
        "mechanical_avg": mech_avg,
        "subjective_avg": subj_avg,
        "entries": entries,
    }


def compute_health_score(
    dimension_scores: dict,
    *,
    score_key: str = "score",
    _enforce_channel_ordering: bool = True,
) -> float:
    """Budget-weighted blend of mechanical and subjective dimension scores."""
    return float(
        compute_health_breakdown(
            dimension_scores,
            score_key=score_key,
            _enforce_channel_ordering=_enforce_channel_ordering,
        )["overall_score"]
    )


__all__ = ["compute_health_breakdown", "compute_health_score"]
