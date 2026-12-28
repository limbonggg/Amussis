"""Per-dimension row construction for health score aggregation."""

from __future__ import annotations

from typing import TypedDict

from amussis.base.coercions import coerce_mapping, coerce_number, coerce_percent
from amussis.base.text_utils import is_numeric
from amussis.engine._scoring.policy.core import (
    MECHANICAL_DIMENSION_WEIGHTS,
    MIN_SAMPLE,
)
from amussis.engine.contracts.review_dimensions.metadata import (
    DISPLAY_NAMES,
    dimension_weight,
)


# Display name -> canonical key, for the rows whose display name is not the
# title-cased key ("High elegance" -> ``high_level_elegance``). A bare
# ``dimension_weight(display)`` returns the 1.0 default for those rows, so
# the subjective average underweighted elegance/contracts/abstraction by
# using 1.0 instead of their configured weights.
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
    partial_scope: bool
    status: str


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


def _subjective_row(name: str, score: float, configured: float) -> _DimensionRow:
    return {
        "name": str(name),
        "score": score,
        "configured_weight": configured,
        "effective_weight": configured,
    }

def _sum_detector_potentials(detectors: dict) -> float | None:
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


def _dimension_checks(data: dict) -> float | None:
    """Return a dimension's check count, recovering it from detector potentials.

    A dimension's ``checks`` is exactly the sum of its detector potentials
    (``results/core.py``), so a payload rebuilt with only
    ``score``/``tier``/``detectors`` still describes its sample. ``None``
    means *unknown*, unlike ``0.0`` (measured, empty) — see ``_mechanical_row``.
    """
    checks = coerce_number(data.get("checks"))
    if checks is not None and checks >= 0:
        return checks
    detectors = data.get("detectors")
    if not isinstance(detectors, dict):
        return None
    return _sum_detector_potentials(detectors)

def _mechanical_row(name: str, score: float, data: dict) -> _DimensionRow:
    checks = _dimension_checks(data)
    configured = max(0.0, _mechanical_dimension_weight(name))
    status: str | None = None
    if checks is None:
        # No evidence volume at all: missing data must not earn the full
        # pool weight a measured clean dimension earns. The row contributes
        # nothing and says why; if every mechanical weight vanishes the
        # pool guard answers 100 with this status on the record.
        sample_factor: float | None = None
        effective = 0.0
        status = "evidence_missing"
    else:
        sample_factor = min(1.0, checks / MIN_SAMPLE) if checks > 0 else 0.0
        effective = configured * sample_factor
        if checks == 0:
            status = "measured_zero"
    row: _DimensionRow = {
        "name": str(name),
        "score": score,
        "checks": checks,
        "sample_factor": sample_factor,
        "configured_weight": configured,
        "effective_weight": effective,
    }
    if status is not None:
        row["status"] = status
    return row


def _dimension_partial_scope(data: dict) -> bool:
    """Whether a persisted dimension payload was fed by incomplete potentials.

    ``state_integration_dimensions._mark_partial_scope_dimensions`` writes
    the boolean on freshly measured rows; a carried copy keeps the key it
    copied, so reading the boolean alone discloses either origin.
    """
    return bool(data.get("partial_scope"))


def _dimension_carried_forward(data: dict) -> bool:
    """Whether a persisted dimension payload is a prior-scan value.

    ``state_integration._carried_forward_dimension`` writes the boolean and the
    ``"carried_forward"`` status token together; either one present means this
    scan did not measure the dimension, so reading both keeps a sparse payload
    that kept only half the pair disclosed. The token is spelled here, not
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
    missing the chain reaches the lenient value directly, so the two
    aggregates still agree (equal, never inverted). ``score_key="score"``
    has nothing below it and keeps its own default.

    Only *missing* keys fall back: a present-but-corrupt field resolves
    through ``coerce_percent`` to the absent default 0.0 in its own
    channel. ``_categorize_dimension_row`` then clamps the row to the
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


def _clamp_channel_score(data: dict, score_key: str, score: float) -> float:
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
        return min(score, strict_resolved)
    if score_key == "strict":
        return min(score, _resolve_channel_score(data, "score"))
    return score


def _apply_dimension_status(row: _DimensionRow, data: dict) -> None:
    row["carried_forward"] = _dimension_carried_forward(data)
    row["partial_scope"] = _dimension_partial_scope(data)
    # ``evidence_missing`` outranks both labels (booleans still disclose);
    # a carried row keeps its carried label over the partial one it copied.
    if row.get("status") == "evidence_missing":
        return
    if row["carried_forward"]:
        row["status"] = "carried_forward"
    elif row["partial_scope"]:
        row["status"] = "partial_scope"


def _categorize_dimension_row(
    name: str,
    data: dict,
    *,
    score_key: str,
    enforce_channel_ordering: bool = True,
) -> tuple[str, _DimensionRow]:
    score = _resolve_channel_score(data, score_key)
    if enforce_channel_ordering:
        score = _clamp_channel_score(data, score_key, score)
    if "subjective_assessment" in coerce_mapping(data.get("detectors")):
        configured = max(0.0, _subjective_dimension_weight(name, data))
        pool, row = "subjective", _subjective_row(name, score, configured)
    else:
        pool, row = "mechanical", _mechanical_row(name, score, data)
    _apply_dimension_status(row, data)
    return pool, row

