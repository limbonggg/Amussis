"""Dimension materialization for score recomputation.

Builds the ``dimension_scores`` map the score tuple is aggregated from:
carried-forward rows, subjective placeholders and measured rows, plus the
aggregate over them. Pure functions of the state mappings they are handed."""

from __future__ import annotations

from collections.abc import Mapping, Set as AbstractSet
from typing import Any, cast

from amussis.base.coercions import coerce_mapping, coerce_number, coerce_percent
from amussis.base.rounding import display_score
from amussis.engine.contracts.review_dimensions.keys import normalize_dimension_name
from amussis.engine._scoring.policy.core import detector_policy
from amussis.engine._scoring.results.core import ScoreBundle, compute_health_score
from amussis.engine._scoring.state_coverage import (
    apply_scan_coverage_to_dimension_scores as _apply_scan_coverage_to_dimension_scores,
)
from amussis.engine._scoring.subjective.core import (
    DISPLAY_NAMES,
    placeholder_assessment,
)
from amussis.engine.contracts.state_types import DimensionScore, StateModel

def _aggregate_scores(dim_scores: dict) -> dict[str, float]:
    """Derive the four aggregate scores from dimension-level data.

    A carried-forward dimension stays in the aggregate at its recorded weight.
    Excluding it would renormalize the pools every time a phase is skipped
    (``--skip-slow``, ``--profile objective``) or a detector flakes in and out,
    so a dimension that stops being detected could *raise* the headline score.
    That instability is why the earlier exclusion was reverted; the price of
    stability is that a prior-scan value contributes, so the per-dimension
    payload marks it (``carried_forward``/``status``) and the score stays
    explainable rather than silently mixing stale and fresh measurements.
    """
    readable = {n: d for n, d in dim_scores.items() if isinstance(d, dict)}
    mechanical = {
        n: d
        for n, d in readable.items()
        if "subjective_assessment" not in coerce_mapping(d.get("detectors"))
    }
    return {
        "overall_score": compute_health_score(readable),
        "strict_score": compute_health_score(readable, score_key="strict"),
        "objective_score": compute_health_score(mechanical),
        "verified_strict_score": compute_health_score(
            readable,
            score_key="verified_strict_score",
        ),
    }

def _publish_aggregate_scores(state: StateModel, dim_scores: dict) -> None:
    """Assign the four aggregate score keys individually onto a StateModel.

    ``state.update(_aggregate_scores(...))`` is rejected by the TypedDict seam:
    the mapping carries exactly these four keys, so publish them one at a time.
    """
    aggregated = _aggregate_scores(dim_scores)
    state["overall_score"] = aggregated["overall_score"]
    state["strict_score"] = aggregated["strict_score"]
    state["objective_score"] = aggregated["objective_score"]
    state["verified_strict_score"] = aggregated["verified_strict_score"]


def _unscored_subjective_dimension(data: Mapping[str, object]) -> bool:
    """Whether a dimension entry is a subjective placeholder (no evidence yet)."""
    meta = coerce_mapping(
        coerce_mapping(data.get("detectors")).get("subjective_assessment")
    )
    return bool(meta.get("placeholder"))

_CARRIED_FORWARD_STATUS = "carried_forward"

def _detector_payload(value: object) -> dict:
    """Read a persisted detector map as a mapping of detector metadata.

    ``detectors`` comes from persisted state, so it can be any JSON value, and
    every consumer treats it as a mapping of mappings (``.get``/``in``/``.items``
    then ``meta["potential"]``). A ``null`` or numeric payload raised out of the
    carry loop itself, which runs inside the scan's state update — a corrupt
    dimension entry crashed the scan, not merely a render.

    Non-mapping entries are dropped rather than passed through: no reader can
    use them, and ``results.health._dimension_checks`` already skips them when
    it sums potentials, so dropping them cannot change a weight.
    """
    return {
        name: meta
        for name, meta in coerce_mapping(value).items()
        if isinstance(meta, dict)
    }

def _strict_detector_payload(value: object) -> dict | None:
    """Read a persisted strict-channel detector map, or ``None`` when unusable.

    ``None`` means "no strict channel": the status reader then rebuilds it from
    the findings, which is better than reporting a strict score backed by
    entries no reader can index.
    """
    if not isinstance(value, dict):
        return None
    usable = _detector_payload(value)
    if usable or not value:
        return usable
    return None

def _carried_forward_checks(carried: dict) -> float:
    """Recover a carried dimension's check count from its detector potentials.

    A dimension's ``checks`` is exactly the sum of its detector potentials
    (``results/core.py``), so the count survives a payload that only kept
    ``score``/``tier``/``detectors`` — the shape
    ``results.health._dimension_checks`` already recovers from, and the shape a
    carried entry inherits verbatim from a sparse prior state.

    The aggregate recovers the weight that way on its own, but the renderers
    that index ``data["checks"]`` directly (``status``'s dimension table) do
    not: a carried entry without the field crashed the table while the headline
    score still counted the dimension. Writing the recovered value keeps the
    two consumers in agreement and leaves the weight untouched, because it is
    the same number ``_dimension_checks`` would have derived.
    """
    total = 0.0
    for detector_meta in _detector_payload(carried.get("detectors")).values():
        potential = coerce_number(detector_meta.get("potential"))
        if potential is not None:
            total += max(0.0, potential)
    return total

def _carried_score(value: object) -> float:
    """A persisted score, or the documented absent default when it is corrupt.

    Three rules, all taken from elsewhere rather than invented here:

    * the domain rule is ``base.coercions.coerce_percent`` — inside 0-100, or
      "not a score". No clamp to either end, because ``500 -> 100.0`` would
      present a corrupt value as a *perfect* dimension: the one number nobody
      investigates, and the exact failure this contract forbids.
    * the rounding rule is ``base.rounding.display_score`` — the one the
      writer applies when it stores a fresh aggregate
      (``results.core.compute_dimension_scores_by_mode``) and every renderer
      applies when it formats a value. A carried payload re-publishes a
      stored score, so it conforms to the same convention: a legacy payload
      kept as the raw 99.96 it was scored with re-entered the pool unrounded,
      and the stored value (99.96) disagreed with every displayed copy of it
      (99.9). ``display_score`` is idempotent, so the routine second
      application through ``normalize_and_repair`` does not drift.
    * the absent default is ``0.0``, which is what the aggregate itself applies
      (``results.health._categorize_dimension_row``: ``coerce_percent(...)``
      then ``0.0 if None``). Matching it is what keeps the carried entry, the
      breakdown row and the headline telling one story; a carried ``n/a`` next
      to a breakdown that counts ``0.0`` is the reconciliation failure this
      contract forbids.

    Absence is not an option at this layer even though it reads better: the
    payload's ``score`` is subscripted directly by
    ``next/render_scoring.render_dimension_context`` and
    ``_state.merge_history._scan_score_snapshot``, so dropping the key raises
    ``KeyError`` on the ``next`` path and on every scan that records history.
    """
    score = coerce_percent(value)
    return 0.0 if score is None else display_score(score)

def _normalized_count(value: float) -> int | float:
    return int(value) if value.is_integer() else value


def _normalize_carried_scores(carried: dict, score: float) -> None:
    carried["score"] = score
    for score_key in ("strict", "verified_strict_score"):
        if score_key in carried:
            carried[score_key] = _carried_score(carried[score_key])
    # Backfill the channel this scan could not measure from the one below it
    # on the lenient >= strict >= verified-strict ladder. A legacy payload
    # without ``verified_strict_score`` must never re-enter the aggregate
    # reading its lenient ``score`` as the verified value — that is the
    # verified > strict inversion ``results.health._fallback_score`` also
    # guards, and the persisted copy states the same fact so no reader has
    # to re-derive it. A *corrupt* present value stays ``_carried_score``'s
    # documented 0.0: unreadable is not absent.
    if "strict" not in carried:
        carried["strict"] = score
    if "verified_strict_score" not in carried:
        carried["verified_strict_score"] = carried["strict"]


def _normalize_carried_checks(carried: dict) -> None:
    checks = coerce_number(carried.get("checks"))
    if checks is not None and checks >= 0:
        carried["checks"] = _normalized_count(checks)
        return
    recovered = _carried_forward_checks(carried)
    if recovered > 0:
        carried["checks"] = _normalized_count(recovered)
        return
    if not (checks is None and "checks" in carried):
        carried["checks"] = None


def _normalize_carried_counts(carried: dict) -> None:
    for count_key in ("failing", "strict_failing"):
        if count_key not in carried:
            continue
        count = coerce_number(carried[count_key])
        if count is None or count < 0:
            del carried[count_key]
        else:
            carried[count_key] = int(count)


def _normalize_carried_strict_detectors(carried: dict) -> None:
    if "strict_detectors" not in carried:
        return
    strict_detectors = _strict_detector_payload(carried["strict_detectors"])
    if strict_detectors is None:
        del carried["strict_detectors"]
        return
    carried["strict_detectors"] = strict_detectors


def _carried_forward_dimension(prev_data: dict) -> dict:
    """Return the per-dimension payload for a dimension this scan did not measure.

    The value still contributes to the aggregate (see ``_aggregate_scores``),
    so the entry must state that it is a prior-scan value: ``carried_forward``
    is the boolean existing renderers branch on, and ``status`` is the stable
    token that keeps a carried dimension distinguishable from a fresh
    measurement without a renderer having to know the boolean exists.
    """
    carried = {
        **prev_data,
        "carried_forward": True,
        "status": _CARRIED_FORWARD_STATUS,
    }
    score = _carried_score(carried.get("score"))
    _normalize_carried_scores(carried, score)
    _normalize_carried_checks(carried)
    carried["detectors"] = _detector_payload(carried.get("detectors"))
    _normalize_carried_counts(carried)
    _normalize_carried_strict_detectors(carried)
    # Coverage metadata describes the scan that produced a measurement, and a
    for coverage_key in (
        "coverage_status",
        "coverage_confidence",
        "coverage_impacts",
    ):
        carried.pop(coverage_key, None)
    return carried

def _copy_detector_meta(value: object) -> dict:
    return {
        det: dict(meta)
        for det, meta in coerce_mapping(value).items()
        if isinstance(meta, dict)
    }


def _fresh_dimension_entry(
    name: str,
    lenient_scores: Mapping[str, dict],
    strict_scores: Mapping[str, dict],
    verified_strict_scores: Mapping[str, dict],
) -> DimensionScore:
    lenient = lenient_scores[name]
    strict = strict_scores[name]
    return DimensionScore(
        score=lenient["score"],
        strict=strict["score"],
        verified_strict_score=verified_strict_scores[name]["score"],
        checks=lenient["checks"],
        failing=lenient["failing"],
        strict_failing=strict["failing"],
        tier=lenient["tier"],
        detectors=_copy_detector_meta(lenient.get("detectors")),
        strict_detectors=_copy_detector_meta(strict.get("detectors")),
    )


def _zero_subjective_detector_weight(
    data: Mapping[str, object], detectors_key: str
) -> None:
    detectors = data.get(detectors_key)
    if not isinstance(detectors, dict):
        return
    meta = detectors.get("subjective_assessment")
    if isinstance(meta, dict):
        meta["configured_weight"] = 0.0


def _zero_unscored_subjective_weights(
    dimension_scores: Mapping[str, Mapping[str, object]],
) -> None:
    for data in dimension_scores.values():
        if not _unscored_subjective_dimension(data):
            continue
        _zero_subjective_detector_weight(data, "detectors")
        _zero_subjective_detector_weight(data, "strict_detectors")


def _carry_missing_dimensions(
    state: StateModel,
    prev_dim_scores: dict,
) -> set[str]:
    dimension_scores = cast(dict[str, Any], state["dimension_scores"])
    carried_forward_names: set[str] = set()
    for dim_name, prev_data in prev_dim_scores.items():
        if dim_name in dimension_scores:
            continue
        if not isinstance(prev_data, dict):
            continue
        if "subjective_assessment" in _detector_payload(prev_data.get("detectors")):
            continue
        dimension_scores[dim_name] = _carried_forward_dimension(prev_data)
        carried_forward_names.add(dim_name)
    return carried_forward_names


def _measured_dimension_scores(
    dimension_scores: Mapping[str, Mapping[str, object]],
    carried_forward_names: set[str],
) -> dict[str, Mapping[str, object]]:
    return {
        name: data
        for name, data in dimension_scores.items()
        if name not in carried_forward_names
    }


def _materialize_dimension_scores(
    state: StateModel,
    bundle: ScoreBundle,
) -> None:
    """Write dimension scores from a score bundle into state, carrying forward old dims."""
    lenient_scores = bundle.dimension_scores
    strict_scores = bundle.strict_dimension_scores
    verified_strict_scores = bundle.verified_strict_dimension_scores

    prev_dim_scores = dict(coerce_mapping(state.get("dimension_scores")))

    # Copy the detector payloads: ``coerce_mapping`` returns the bundle's own
    # dicts, so writing through them mutated the caller's bundle.
    # Placeholder weights are already zero at the source
    # (``subjective.core._subjective_dimension_entry``); the zeroing below is
    # a defensive restatement for rows that arrive weighted anyway, applied
    # to the copies so the bundle is never touched.
    state["dimension_scores"] = {
        name: _fresh_dimension_entry(
            name, lenient_scores, strict_scores, verified_strict_scores
        )
        for name in lenient_scores
    }

    _zero_unscored_subjective_weights(state["dimension_scores"])
    carried_forward_names = _carry_missing_dimensions(state, prev_dim_scores)

    # coverage metadata must not be projected onto it: it was listed among the
    _apply_scan_coverage_to_dimension_scores(
        state,
        dimension_scores=_measured_dimension_scores(
            state["dimension_scores"], carried_forward_names
        ),
    )
    _publish_aggregate_scores(state, state["dimension_scores"])

def _partial_scope_hits(
    wanted: set[str],
    payload_detectors: dict,
    dim_name: str,
) -> list[str]:
    return sorted(
        name
        for name in wanted
        if name in payload_detectors
        or detector_policy(name).dimension == dim_name
    )


def _partial_scope_scopes(
    hits: list[str],
    scopes_by_detector: Mapping[str, object],
) -> list[str]:
    return sorted(
        {
            str(scope)
            for detector in hits
            for scope in coerce_mapping(scopes_by_detector).get(detector, ())
            if isinstance(scope, str) and scope
        }
    )


def _mark_dimension_partial_scope(
    dim_name: str,
    data: dict,
    wanted: set[str],
    scopes_by_detector: Mapping[str, object],
) -> None:
    payload_detectors = _detector_payload(data.get("detectors"))
    hits = _partial_scope_hits(wanted, payload_detectors, dim_name)
    if not hits:
        return
    data["partial_scope"] = True
    data["partial_detectors"] = hits
    data["partial_scopes"] = _partial_scope_scopes(hits, scopes_by_detector)


def _mark_partial_scope_dimensions(
    state: StateModel,
    partial_detectors: AbstractSet[str] | set[str],
    scopes_by_detector: Mapping[str, object],
) -> None:
    """Mark freshly measured dimensions fed by incomplete potentials.

    A dimension whose participating detectors include one whose denominator
    was an incomplete headline (kept for its counted findings), a clean
    incomplete entry that abstained from the vote, or a synthesized
    substitute does not describe a complete project measurement, so the
    payload states that basis where every reader of ``dimension_scores``
    can see it: ``partial_scope`` plus the detector and scope lists
    behind it. An abstained detector is absent from the dimension payload
    by construction, so a hit also counts when the detector's policy
    dimension is this dimension. Carried-forward rows keep their own mark
    (and any partial keys a prior payload already carries, copied by the
    carry), so only rows this recompute measured are stamped here.
    """
    if not partial_detectors:
        return
    wanted = set(partial_detectors)
    for dim_name, data in coerce_mapping(state.get("dimension_scores")).items():
        if not isinstance(data, dict) or data.get("carried_forward"):
            continue
        _mark_dimension_partial_scope(dim_name, data, wanted, scopes_by_detector)


def _carry_prior_mechanical_dimensions(state: StateModel) -> bool:
    """Re-report prior mechanical dimensions when this scan measured nothing.

    Reached from the "no active checks" branch, where every detector reported a
    zero denominator: nothing was measured at all. That is not the same as
    "found nothing wrong", so prior scores must still be reported — as carried
    values, at their recorded weight, marked like any other carried dimension —
    instead of being replaced by a fabricated 100 with an empty breakdown.

    Returns whether anything was carried. A state with no prior mechanical
    dimensions keeps the historical perfect-score result, which is the only case
    where 100 is honest: there was never a measurement to contradict it.
    """
    prior = coerce_mapping(state.get("dimension_scores"))
    carried: dict[str, Any] = {}
    for name, data in prior.items():
        if not isinstance(data, dict):
            continue
        if "subjective_assessment" in _detector_payload(data.get("detectors")):
            continue
        carried[name] = _carried_forward_dimension(data)
    if not carried:
        return False
    state["dimension_scores"] = carried
    _publish_aggregate_scores(state, carried)
    return True

def _subjective_dimension_assessment_key(name: str, data: dict) -> str:
    """The ``subjective_assessments`` key a published dimension entry came from."""
    meta = coerce_mapping(
        coerce_mapping(data.get("detectors")).get("subjective_assessment")
    )
    key = meta.get("dimension_key")
    if isinstance(key, str) and key.strip():
        return normalize_dimension_name(key)
    display_name = " ".join(name.lower().split())
    for dimension_key, display in DISPLAY_NAMES.items():
        if " ".join(display.lower().split()) == display_name:
            return dimension_key
    return normalize_dimension_name(name)

def _measured_subjective_dimensions(state: StateModel) -> dict[str, dict]:
    """Prior subjective rows whose assessment is still a real measurement."""
    dimensions = coerce_mapping(state.get("dimension_scores"))
    assessments = coerce_mapping(state.get("subjective_assessments"))
    measured: dict[str, dict] = {}
    for name, data in dimensions.items():
        if not isinstance(data, dict):
            continue
        if "subjective_assessment" not in _detector_payload(data.get("detectors")):
            continue
        payload = assessments.get(
            _subjective_dimension_assessment_key(str(name), data)
        )
        if not isinstance(payload, dict) or placeholder_assessment(payload):
            continue
        measured[name] = _carried_forward_dimension(data)
    return measured
