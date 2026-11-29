"""Health score aggregation helpers."""

from __future__ import annotations

from typing import NotRequired, TypedDict

from amussis.base.coercions import coerce_mapping, coerce_number, coerce_percent
from amussis.base.text_utils import is_numeric
from amussis.engine._scoring.policy.core import (
    MECHANICAL_DIMENSION_WEIGHTS,
    MECHANICAL_WEIGHT_FRACTION,
    MIN_SAMPLE,
    SUBJECTIVE_DIMENSION_WEIGHTS,
    SUBJECTIVE_WEIGHT_FRACTION,
)
from amussis.base.rounding import display_score


class _DimensionRow(TypedDict, total=False):
    """A per-dimension row before pool shares are known.

    ``total=False`` because the two builders write different subsets: a
    subjective row has no ``checks`` at all, while a mechanical row always has
    one — as a number, or as ``None`` when the sample size is unknown.  Spelling
    the keys out is what keeps ``row["score"]`` a ``float`` instead of a
    ``float | str | None`` that every reader would have to re-narrow.
    """

    name: str
    score: float
    checks: float | None
    sample_factor: float | None
    configured_weight: float
    effective_weight: float
    #: Written by ``_categorize_dimension_row`` for both pools; ``status`` is
    #: the ``"carried_forward"`` token and is present only on a carried row.
    carried_forward: bool
    status: str


class HealthBreakdownEntry(TypedDict):
    """Per-dimension contribution row used in score transparency output."""

    name: str
    pool: str
    score: float
    #: ``None`` means the sample size is unknown — the row is still scored, at
    #: full weight, so a display must render it as ``n/a`` rather than 0.
    checks: float | None
    sample_factor: float | None
    configured_weight: float
    effective_weight: float
    pool_share: float
    overall_per_point: float
    overall_contribution: float
    overall_drag: float
    #: Whether this row's score is a prior-scan value rather than a measurement
    #: from this scan. Always present, so a consumer can tell a carried
    #: dimension from a fresh one without cross-referencing ``dimension_scores``.
    carried_forward: bool
    #: The stable ``"carried_forward"`` token, written together with the boolean
    #: above and absent on a measured row — the same pair, with the same
    #: presence rules, as ``DimensionScore`` in the persisted state.
    status: NotRequired[str]


class HealthBreakdown(TypedDict):
    """Typed shape returned by ``compute_health_breakdown``."""

    overall_score: float
    mechanical_fraction: float
    subjective_fraction: float
    mechanical_avg: float
    subjective_avg: float | None
    entries: list[HealthBreakdownEntry]


def _normalize_dimension_name(name: str) -> str:
    return " ".join(str(name).strip().lower().split())


def _mechanical_dimension_weight(name: str) -> float:
    return float(
        MECHANICAL_DIMENSION_WEIGHTS.get(
            _normalize_dimension_name(name),
            1.0,
        )
    )


def _subjective_dimension_weight(name: str, data: dict) -> float:
    subjective_meta = (
        coerce_mapping(
            coerce_mapping(data.get("detectors")).get("subjective_assessment")
        )
        if isinstance(data, dict)
        else {}
    )
    configured = (
        subjective_meta.get("configured_weight")
        if isinstance(subjective_meta, dict)
        else None
    )
    if is_numeric(configured):
        return max(0.0, float(configured))

    return float(
        SUBJECTIVE_DIMENSION_WEIGHTS.get(
            _normalize_dimension_name(name),
            1.0,
        )
    )


def _empty_health_breakdown() -> HealthBreakdown:
    return {
        "overall_score": 100.0,
        "mechanical_fraction": 1.0,
        "subjective_fraction": 0.0,
        "mechanical_avg": 100.0,
        "subjective_avg": None,
        "entries": [],
    }


def _subjective_row(name: str, score: float, configured: float) -> _DimensionRow:
    return {
        "name": str(name),
        "score": score,
        "configured_weight": configured,
        "effective_weight": configured,
    }

def _dimension_checks(data: dict) -> float | None:
    """Return a dimension's check count, recovering it from detector potentials.

    A dimension's ``checks`` is exactly the sum of its detector potentials
    (``results/core.py``).  Callers that rebuild a dimension payload with only
    ``score``/``tier``/``detectors`` therefore still describe a full sample;
    reading the missing field as zero silently dropped the dimension's effective
    weight to 0.0 and made every ``compute_score_impact`` estimate read 0.0.

    ``None`` means *unknown*: neither the field nor any detector potential
    records a sample size.  That is a different fact from ``0.0`` ("measured,
    and the sample was empty") and the two must not share an encoding.  An
    unknown count read as zero made the dimension weightless, which left a
    non-empty pool with no weight at all and let ``_pool_average`` answer its
    empty-pool default of ``100.0``: a carried 40% dimension then produced a
    perfect headline with nothing on screen to explain it.
    """
    checks = coerce_number(data.get("checks"))
    # A *real* zero is a real zero and stays one. A negative count is corrupt
    # input — no dimension has -5 checks — so it is treated like an unreadable
    # one and the potentials below get the chance to supply the sample size.
    # Accepting it as "0 checks" silently dropped the dimension's weight to 0.0
    # and lifted the headline for a dimension nobody could measure.
    if checks is not None and checks >= 0:
        return checks
    detectors = data.get("detectors")
    if not isinstance(detectors, dict):
        return None
    total = 0.0
    found = False
    for detector_meta in detectors.values():
        if not isinstance(detector_meta, dict):
            continue
        # Same read as ``checks`` above, and as ``_carried_forward_checks``: a
        # persisted ``"400"`` is the count it spells, so a legacy payload
        # cannot get two answers from one recovery rule.
        potential = coerce_number(detector_meta.get("potential"))
        # A negative potential is corrupt for the same reason a negative
        # ``checks`` is: it is not a measurement of zero, it is not a
        # measurement at all. Counting it as one would put the dimension back
        # on the weightless path this function exists to close.
        if potential is not None and potential >= 0:
            found = True
            total += potential
    # No detector recorded a potential either, so the sample size is unknown
    # rather than empty.
    return total if found else None

def _mechanical_row(name: str, score: float, data: dict) -> _DimensionRow:
    checks = _dimension_checks(data)
    configured = max(0.0, _mechanical_dimension_weight(name))
    if checks is None:
        # An unknown sample size cannot be damped for sample size, and it must
        # not be dropped either: dropping it left the pool weightless, which
        # made ``_pool_average`` answer its empty-pool default of 100.0 for a
        # pool that did contain a 40% dimension. Full weight is the only
        # non-arbitrary reading of "no damping applies", and for a below-100
        # score it is the conservative one — the headline moves toward the
        # measurement instead of away from it.
        sample_factor: float | None = None
        effective = configured
    else:
        sample_factor = min(1.0, checks / MIN_SAMPLE) if checks > 0 else 0.0
        effective = configured * sample_factor
    return {
        "name": str(name),
        "score": score,
        "checks": checks,
        "sample_factor": sample_factor,
        "configured_weight": configured,
        "effective_weight": effective,
    }


def _dimension_carried_forward(data: dict) -> bool:
    """Whether a persisted dimension payload is a prior-scan value.

    ``state_integration._carried_forward_dimension`` writes the boolean and the
    ``"carried_forward"`` status token together; either one present means this
    scan did not measure the dimension. Reading both keeps a sparse payload
    that kept only half of the pair disclosed, and a measured dimension —
    which carries neither — stays unmarked. The token is spelled here, not
    imported: the writer imports this module's package, so the dependency
    cannot run the other way.
    """
    return bool(data.get("carried_forward")) or data.get("status") == "carried_forward"


def _categorize_dimension_row(
    name: str,
    data: dict,
    *,
    score_key: str,
) -> tuple[str, _DimensionRow]:
    # An absent score is 0.0 (the documented absent default); a corrupt one is
    # not a number the score can use, so it reads as absent too. Without this,
    # ``"40"`` scored 40.0 and ``None`` raised TypeError — three surfaces, three
    # answers for one dimension.
    #
    # A value outside the documented 0-100 domain is corrupt for the same
    # reason, so it takes the same absent default. It must NOT clamp to 100.0:
    # presenting a persisted ``500`` as a perfect dimension is the failure this
    # guard exists to stop — a perfect score is the one number nobody
    # investigates. Falling to the absent default can only over-flag.
    score = coerce_percent(data.get(score_key, data.get("score", 0.0)))
    score = 0.0 if score is None else score
    if "subjective_assessment" in coerce_mapping(data.get("detectors")):
        configured = max(0.0, _subjective_dimension_weight(name, data))
        pool, row = "subjective", _subjective_row(name, score, configured)
    else:
        pool, row = "mechanical", _mechanical_row(name, score, data)
    # The carried mark must survive into the breakdown entry: the aggregate
    # counts a carried dimension at full weight, so an entry without the mark
    # is weight without disclosure — the failure the dimension table's carried
    # suffix exists to prevent, repeated on the second field of the payload.
    row["carried_forward"] = _dimension_carried_forward(data)
    if row["carried_forward"]:
        row["status"] = "carried_forward"
    return pool, row


def _pool_average(weighted_sum: float, total_weight: float, *, empty_default: float | None) -> float | None:
    if total_weight <= 0:
        return empty_default
    return weighted_sum / total_weight


def _pool_fractions(
    mechanical_weight: float,
    subjective_avg: float | None,
) -> tuple[float, float]:
    if subjective_avg is None:
        return 1.0, 0.0
    if mechanical_weight == 0:
        return 0.0, 1.0
    return MECHANICAL_WEIGHT_FRACTION, SUBJECTIVE_WEIGHT_FRACTION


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
) -> HealthBreakdown:
    """Return pool averages and weighted contribution breakdown for score transparency."""
    if not dimension_scores:
        return _empty_health_breakdown()

    mech_sum = 0.0
    mech_weight = 0.0
    subj_sum = 0.0
    subj_weight = 0.0
    mechanical_rows: list[_DimensionRow] = []
    subjective_rows: list[_DimensionRow] = []

    for name, data in dimension_scores.items():
        pool, row = _categorize_dimension_row(name, data, score_key=score_key)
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

    mech_avg = float(_pool_average(mech_sum, mech_weight, empty_default=100.0))
    subj_avg = _pool_average(subj_sum, subj_weight, empty_default=None)
    mechanical_fraction, subjective_fraction = _pool_fractions(
        mech_weight,
        subj_avg,
    )
    overall_score = _overall_health_score(
        mech_avg,
        subj_avg,
        mechanical_fraction=mechanical_fraction,
        subjective_fraction=subjective_fraction,
    )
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
) -> float:
    """Budget-weighted blend of mechanical and subjective dimension scores."""
    return float(
        compute_health_breakdown(dimension_scores, score_key=score_key)[
            "overall_score"
        ]
    )


__all__ = ["compute_health_breakdown", "compute_health_score"]
