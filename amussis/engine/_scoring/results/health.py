"""Health score aggregation helpers."""

from __future__ import annotations

from typing import NotRequired, TypedDict, overload

from amussis.base.coercions import coerce_mapping, coerce_number, coerce_percent
from amussis.base.text_utils import is_numeric
from amussis.engine._scoring.policy.core import (
    MECHANICAL_DIMENSION_WEIGHTS,
    MECHANICAL_WEIGHT_FRACTION,
    MIN_SAMPLE,
    SUBJECTIVE_WEIGHT_FRACTION,
    subjective_pool_fraction,
)
from amussis.base.rounding import display_score
from amussis.engine.contracts.review_dimensions.metadata import (
    DISPLAY_NAMES,
    dimension_weight,
)

# Display name -> canonical key, for the rows whose display name is not the
# title-cased key ("High elegance" -> ``high_level_elegance``). A bare
# ``dimension_weight(display)`` returns the 1.0 default for those rows, so
# the subjective average underweighted elegance/contracts/abstraction by
# using 1.0 instead of their configured weights (S9/D-C groundwork).
_SUBJECTIVE_KEY_BY_DISPLAY = {
    display.lower(): key for key, display in DISPLAY_NAMES.items()
}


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
    carried_forward: bool
    status: str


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
    subjective_meta = coerce_mapping(
        coerce_mapping(data.get("detectors")).get("subjective_assessment")
    )
    configured: object = subjective_meta.get("configured_weight")
    # isinstance narrows object; is_numeric owns the bool and finite policy.
    if isinstance(configured, (int, float)) and is_numeric(configured):
        return max(0.0, float(configured))

    # No persisted weight: resolve the display name to its canonical key
    # first ("High elegance" -> ``high_level_elegance``), because the
    # metadata registry is keyed by canonical key and a display-name lookup
    # silently defaults those dimensions to 1.0.
    key = _SUBJECTIVE_KEY_BY_DISPLAY.get(name.lower())
    if key is not None:
        return dimension_weight(key)
    return dimension_weight(name)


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
        potential = coerce_number(detector_meta.get("potential"))
        if potential is not None and potential >= 0:
            found = True
            total += potential
    return total if found else None

def _mechanical_row(name: str, score: float, data: dict) -> _DimensionRow:
    checks = _dimension_checks(data)
    configured = max(0.0, _mechanical_dimension_weight(name))
    if checks is None:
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


def _fallback_score(data: dict, score_key: str) -> object:
    """The persisted value a missing ``score_key`` falls back to.

    The channels are nested — lenient >= strict >= verified-strict — so the
    fallback must never read *up* the ladder: a dimension persisted without
    ``verified_strict_score`` (a legacy payload, or one the carry path did
    not backfill) read its lenient ``score`` as its verified score and the
    verified aggregate exceeded the strict one it is supposed to sit under.
    A missing verified value therefore resolves to the strict value, and a
    missing strict value to the lenient one. When both neighbours are
    missing the chain reaches the lenient value directly, but the strict
    channel resolves to that same lenient value, so the two aggregates
    still agree (equal, never inverted). ``score_key="score"`` has nothing
    below it and keeps its own default.

    Only *missing* keys fall back: a present-but-corrupt field resolves
    through ``coerce_percent`` to the per-field absent default 0.0 in its
    own channel. ``_categorize_dimension_row`` then clamps the row to the
    channel below (verified rows to the strict-resolved value, strict rows
    to the lenient value), so per-dimension nesting holds even beside a
    corrupt neighbour — and the breakdown entries, which carry the clamped
    row score, reconcile with the headline. Recorded values are never
    rewritten; the clamp lives only in the row the aggregate reads.
    """
    if score_key == "verified_strict_score":
        return data.get("strict", data.get("score", 0.0))
    return data.get("score", 0.0)


def _resolve_channel_score(data: dict, score_key: str) -> float:
    """One channel's value for a row: missing-key ladder, then 0.0 if corrupt."""
    resolved = coerce_percent(
        data.get(score_key, _fallback_score(data, score_key))
    )
    return 0.0 if resolved is None else resolved


def _categorize_dimension_row(
    name: str,
    data: dict,
    *,
    score_key: str,
    enforce_channel_ordering: bool = True,
) -> tuple[str, _DimensionRow]:
    score = _resolve_channel_score(data, score_key)
    if enforce_channel_ordering:
        # Clamp down the ladder so the row itself never inverts — a corrupt
        # strict beside a readable verified (or corrupt lenient beside a
        # readable strict) resolves the lower channel to 0.0 and higher
        # rows follow it down, transitively (verified follows strict follows
        # lenient). Clamping the row (not just the aggregate) keeps
        # breakdown entries summing to the headline.
        if score_key == "verified_strict_score":
            strict_resolved = min(
                _resolve_channel_score(data, "strict"),
                _resolve_channel_score(data, "score"),
            )
            score = min(score, strict_resolved)
        elif score_key == "strict":
            score = min(score, _resolve_channel_score(data, "score"))
    if "subjective_assessment" in coerce_mapping(data.get("detectors")):
        configured = max(0.0, _subjective_dimension_weight(name, data))
        pool, row = "subjective", _subjective_row(name, score, configured)
    else:
        pool, row = "mechanical", _mechanical_row(name, score, data)
    row["carried_forward"] = _dimension_carried_forward(data)
    if row["carried_forward"]:
        row["status"] = "carried_forward"
    return pool, row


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
    """Pool shares of the headline under D-C coverage scaling.

    The subjective pool spends ``SUBJECTIVE_WEIGHT_FRACTION`` scaled by the
    assessed share of the configured subjective weight
    (:func:`subjective_pool_fraction`); the remainder renormalizes to the
    mechanical pool. With no assessed weight there is no subjective pool
    (100% mechanical), and with no mechanical weight the score is 100%
    subjective regardless of coverage. Assessing every configured
    dimension restores the full 25/75 split exactly.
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
    otherwise invert the tuple (S2 residual). ``score`` itself has no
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
    the channel below it (S2 residual). Score-impact simulation opts out:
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
