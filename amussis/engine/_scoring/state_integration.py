"""Bridge between state persistence and scoring computation.

This module owns the score-recomputation step that runs before state is written.
The dependency direction is: _scoring/state_integration -> _state (reads state),
_scoring/state_integration -> _scoring (calls scoring functions).
State persistence calls this module, never the reverse.
"""
from __future__ import annotations

from amussis.base.coercions import (
    coerce_count,
    coerce_mapping,
    coerce_number,
    coerce_percent,
)
from amussis.base.enums import issue_status_tokens
from amussis.base.rounding import display_score
from amussis.engine._scoring.detection import (
    _detail_mapping,
    _file_based_failures_by_mode,
    _iter_scoring_candidates,
    _loc_file_weight,
    _charges_many_files,
    detector_stats_by_mode,
    issue_scoring_zone,
    merge_potentials,
)
from amussis.engine._scoring.policy.core import (
    ScoreMode,
    detector_policy,
    is_failure,
)
from amussis.engine._scoring.results.core import (
    ScoreBundle,
    compute_health_score,
    compute_score_bundle,
)
from amussis.engine._scoring.state_coverage import (
    apply_scan_coverage_to_dimension_scores as _apply_scan_coverage_to_dimension_scores,
)
from amussis.engine._scoring.state_integration_subjective import (
    _apply_subjective_integrity_policy,
    _normalize_integrity_target,
    _subjective_integrity_baseline,
)
from amussis.engine._scoring.subjective.core import (
    DISPLAY_NAMES,
    _normalize_dimension_key,
    _placeholder_assessment,
)
from amussis.engine._state.issue_semantics import is_scoring_excluded_detector
from amussis.engine._state.schema import (
    StateModel,
    ensure_state_defaults,
    scan_source,
    work_items_of,
)
from amussis.engine._state.scope import path_scoped_issues, scan_path_of

_EMPTY_COUNTERS = tuple(sorted(issue_status_tokens()))

# Modes whose score a synthesized denominator has to cover. `verified_strict`
# is deliberately absent: it charges `fixed`/`false_positive` findings until a
# scan corroborates them, and synthesizing a denominator from already-resolved
# findings would mark every remediated detector as unscored forever.
_SYNTHESIS_MODES: tuple[ScoreMode, ...] = ("lenient", "strict")

def _count_issues(issues: dict) -> tuple[dict[str, int], dict[int, dict[str, int]]]:
    """Tally per-status counters and per-tier breakdowns."""
    counters = dict.fromkeys(_EMPTY_COUNTERS, 0)
    tier_stats: dict[int, dict[str, int]] = {}

    for issue in issues.values():
        if issue.get("suppressed"):
            continue
        status = issue["status"]
        tier = issue.get("tier", 3)
        counters[status] = counters.get(status, 0) + 1
        tier_counter = tier_stats.setdefault(tier, dict.fromkeys(_EMPTY_COUNTERS, 0))
        tier_counter[status] = tier_counter.get(status, 0) + 1

    return counters, tier_stats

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
    mechanical = {
        n: d
        for n, d in dim_scores.items()
        if "subjective_assessment" not in coerce_mapping(d.get("detectors"))
    }
    return {
        "overall_score": compute_health_score(dim_scores),
        "strict_score": compute_health_score(dim_scores, score_key="strict"),
        "objective_score": compute_health_score(mechanical),
        "verified_strict_score": compute_health_score(
            dim_scores,
            score_key="verified_strict_score",
        ),
    }

def _set_perfect_scores(state: StateModel) -> None:
    """Set all score fields to 100 when there is no measurement at all.

    Only honest for a state that was never scanned: ``scan_source`` reports
    ``"empty"`` when there is no scan metadata and no ``last_scan``.  A scanned
    state whose potentials came back empty (``--skip-slow``, an empty repo) has
    *no denominator*, not a clean bill of health, and there is no prior
    dimension to carry either — so it must abstain rather than publish a
    fabricated 100.  Pre-fix such a state kept the previous scan's real
    aggregate; writing 100 made "measured less" raise the headline.
    """
    state["dimension_scores"] = {}
    state["overall_score"] = 100.0
    state["objective_score"] = 100.0
    state["strict_score"] = 100.0
    state["verified_strict_score"] = 100.0

def _perfect_score_is_honest(state: StateModel) -> bool:
    """Whether 100 is a measurement rather than a default.

    A state that has never been scanned has no evidence to contradict 100.  A
    state that *has* been scanned and now reports no denominator has no
    measurement at all, so the honest answer is the previous scan's aggregate,
    left untouched — not a perfect score that reads as a fresh measurement.
    """
    return scan_source(state) == "empty"


def _resolve_lang_from_state(state: StateModel) -> str | None:
    """Best-effort language detection from state (scan_history > lang_capabilities)."""
    history = state.get("scan_history")
    if isinstance(history, list):
        for entry in reversed(history):
            if isinstance(entry, dict):
                lang = entry.get("lang")
                if isinstance(lang, str) and lang.strip():
                    return lang.strip().lower()
    capabilities = state.get("lang_capabilities")
    if isinstance(capabilities, dict) and len(capabilities) == 1:
        only_lang = next(iter(capabilities.keys()))
        if isinstance(only_lang, str) and only_lang.strip():
            return only_lang.strip().lower()
    return None

def _scorecard_dimensions(state: StateModel) -> set[str] | None:
    """The subjective dimensions this language's scorecard defines, if known."""
    lang_name = _resolve_lang_from_state(state)
    if not lang_name:
        return None
    try:
        from amussis.intelligence.review.dimensions.data import (
            load_dimensions_for_lang,
        )

        dims, _, _ = load_dimensions_for_lang(lang_name)
    except (ImportError, AttributeError):
        return None
    return set(dims) if dims else None

def _subjective_pool(
    state: StateModel,
    assessments: object,
) -> tuple[dict, set[str] | None]:
    """The assessments that may be scored, and the dimensions to render.

    The *score* pool is the assessed dimensions: an unassessed dimension has no
    evidence either way, so it must not be scored at 0. Scoring it capped every
    computed score at the mechanical fraction while the empty-pool branch
    treated the same absence as "nothing to score" — the same findings produced
    100 or 25 depending on whether an unrelated, scoring-excluded potential
    happened to be non-zero (M10).

    Unassessed scorecard dimensions are still *rendered* as placeholders,
    because the review queue derives the dimensions that still need review from
    ``dimension_scores``. ``_materialize_dimension_scores`` gives a placeholder
    zero weight, so rendering one never puts it back in the score.

    The scorecard is also a whitelist: assessment keys arrive from review
    payloads, so a key the language's scorecard does not define is dropped here
    as well as filtered by ``allowed`` — the scoring layer applies ``allowed``
    only to placeholder payloads.
    """
    allowed = _scorecard_dimensions(state)
    if not isinstance(assessments, dict):
        return {}, allowed
    if allowed is None:
        return dict(assessments), None
    return (
        {
            name: payload
            for name, payload in assessments.items()
            if _normalize_dimension_key(name) in allowed
        },
        allowed,
    )

def _can_contribute_to_score(detector: str) -> bool:
    """Whether a detector's potential can reach a dimension score.

    ``compute_dimension_scores_by_mode`` only walks detectors that have both a
    dimension and a tier, so a detector without them contributes nothing no
    matter how many checks it reports. The score gate uses the same predicate
    so the set that decides *whether* to compute equals the set that can
    *move* the result.
    """
    policy = detector_policy(detector)
    return policy.dimension is not None and policy.tier is not None

def _unscored_subjective_dimension(data: dict) -> bool:
    """Whether a dimension entry is a subjective placeholder (no evidence yet)."""
    meta = coerce_mapping(
        coerce_mapping(data.get("detectors")).get("subjective_assessment")
    )
    return bool(meta.get("placeholder"))

# Status token for a dimension whose score comes from an earlier scan. Kept
# beside the ``carried_forward`` boolean so a surface can branch on either
# without knowing the other exists.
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
      investigates, and the exact failure this mission forbids.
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
      mission exists to remove.

    Absence is not an option at this layer even though it reads better: the
    payload's ``score`` is subscripted directly by
    ``next/render_scoring.render_dimension_context`` and
    ``_state.merge_history._scan_score_snapshot``, so dropping the key raises
    ``KeyError`` on the ``next`` path and on every scan that records history.
    """
    score = coerce_percent(value)
    return 0.0 if score is None else display_score(score)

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
    # Every numeric field is re-read as a number, not copied verbatim. A
    # persisted ``"40"`` used to survive in the payload while the aggregate
    # coerced it to 40.0 and ``status``'s focus line read it as its 100.0
    # default — three surfaces, three answers for one dimension. A ``null``
    # crashed the aggregate outright. Falling back to the field's own documented
    # default (0.0 for a score, the recovered check count for ``checks``) keeps
    # the weight the dimension already had, so no dimension can silently change
    # the pool it contributes to.
    score = _carried_score(carried.get("score"))
    carried["score"] = score
    # ``strict`` and ``verified_strict_score`` keep the shape they had: a key
    # the prior entry never recorded is left out, so the aggregate's own chain
    # (``_categorize_dimension_row``: ``data.get(key, data.get("score", 0.0))``)
    # resolves it exactly as it does for a measured dimension, and every display
    # reader uses the same ``.get(key, .get("score"))``.
    #
    # What must NOT happen is borrowing the lenient score for a *corrupt* strict
    # value: strict is at or below lenient by construction, so substituting the
    # lenient number silently raises the strict channel — a corrupt value
    # presented as a better-than-real measurement. The domain rule applies
    # instead, and the aggregate lands on the same absent default.
    for score_key in ("strict", "verified_strict_score"):
        if score_key in carried:
            carried[score_key] = _carried_score(carried[score_key])
    checks = coerce_number(carried.get("checks"))
    if checks is not None and checks >= 0:
        # A whole number stays an int: ``next`` renders the count with
        # ``{checks:,}``, so a coerced ``400.0`` would print "400.0 checks".
        carried["checks"] = int(checks) if checks.is_integer() else checks
    else:
        # A count that is unreadable *or negative* is not a sample size: -5
        # checks is not a measurement, and clamping it to 0.0 threw away the
        # count the detector potentials could still supply (a carried 40%
        # dimension with ``checks: -5`` and ``potential: 400`` went weightless
        # and vanished, headline 99.8 instead of 59.9). Recover the real count
        # from the potentials first.
        #
        # When they cannot supply one either, the sample size is *unknown*, and
        # ``planning.scorecard_dimensions._has_scored_data`` gives that state
        # exactly two encodings: an *absent* count is "no evidence" (row
        # hidden), a *present but unreadable* one is "evidence of unknown size"
        # (row kept, shown ``n/a``). The row must stay visible — a carried 40%
        # dimension that disappears leaves a headline of 99.8 with nothing on
        # screen to explain it — so an absent or negative count becomes
        # ``None``. A key that was present but unreadable keeps its original
        # junk value: there is something to preserve, and rewriting it would
        # discard the only record of what the prior scan wrote.
        recovered = _carried_forward_checks(carried)
        if recovered > 0:
            # Whole counts are written as ``int`` for the same reason the
            # readable branch above is: ``_carried_forward_checks`` sums
            # ``coerce_number`` results, so it is a float. Left as 400.0 the
            # payload was not idempotent under a second application — and a
            # second application is routine: ``save_state`` re-runs this
            # function through ``normalize_and_repair``, so the first carry
            # wrote 400.0 and the save that followed rewrote it as 400.
            carried["checks"] = (
                int(recovered) if recovered.is_integer() else recovered
            )
        elif not (checks is None and "checks" in carried):
            carried["checks"] = None
    carried["detectors"] = _detector_payload(carried.get("detectors"))
    # Counts are *dropped* when unreadable rather than written as 0. A count
    # reader that knows the difference then reports "unknown" (``status``'s
    # focus line does), and one that does not gets its own absent-field default
    # (``scan``'s scorecard does ``int(data.get("failing", 0))``). Writing 0
    # would print a confident "fix 0 items" for a dimension whose count was
    # never readable — the same fabricated-zero failure as a clean 0% score.
    for count_key in ("failing", "strict_failing"):
        if count_key not in carried:
            continue
        count = coerce_number(carried[count_key])
        if count is None or count < 0:
            del carried[count_key]
        else:
            carried[count_key] = int(count)
    # A strict channel no reader can index is no strict channel: drop it so the
    # status reader takes its rebuild path instead of indexing a list or a str.
    if "strict_detectors" in carried:
        strict_detectors = _strict_detector_payload(carried["strict_detectors"])
        if strict_detectors is None:
            del carried["strict_detectors"]
        else:
            carried["strict_detectors"] = strict_detectors
    # Coverage metadata describes the scan that produced a measurement, and a
    # carried value has no such scan: ``status`` already says the value is a
    # prior-scan one. Left in place, a prior ``coverage_status: "partial"`` sat
    # next to ``status: "carried_forward"`` and claimed both "this scan
    # under-sampled me" and "this scan did not measure me". The strip lives in
    # this constructor because two paths carry dimensions
    # (``_materialize_dimension_scores`` and ``_carry_prior_mechanical_dimensions``)
    # and the one that kept it did so only because the strip was written at a
    # single call site.
    for coverage_key in (
        "coverage_status",
        "coverage_confidence",
        "coverage_impacts",
    ):
        carried.pop(coverage_key, None)
    return carried

def _materialize_dimension_scores(
    state: StateModel,
    bundle: ScoreBundle,
) -> None:
    """Write dimension scores from a score bundle into state, carrying forward old dims."""
    lenient_scores = bundle.dimension_scores
    strict_scores = bundle.strict_dimension_scores
    verified_strict_scores = bundle.verified_strict_dimension_scores

    prev_dim_scores = dict(coerce_mapping(state.get("dimension_scores")))

    state["dimension_scores"] = {
        name: dict(
            score=lenient_scores[name]["score"],
            strict=strict_scores[name]["score"],
            verified_strict_score=verified_strict_scores[name]["score"],
            checks=lenient_scores[name]["checks"],
            failing=lenient_scores[name]["failing"],
            # The focus line reports the strict percentage, so its item count
            # and its point delta must come from the strict channel too. Strict
            # counts `wontfix`/`auto_resolved` as failures, so a dimension whose
            # findings were all wontfixed has lenient ``failing == 0`` and
            # strict ``failing > 0``; reading the lenient count next to the
            # strict percentage printed "fix 0 items" for a dimension at 0%.
            strict_failing=strict_scores[name]["failing"],
            tier=lenient_scores[name]["tier"],
            detectors=coerce_mapping(lenient_scores[name].get("detectors")),
            # ``compute_score_impact`` needs each detector's sample size and
            # weighted failure mass in the channel it re-scores. The lenient
            # detector payload cannot stand in for the strict one: wontfixed
            # findings contribute weight to strict and none to lenient.
            strict_detectors=coerce_mapping(strict_scores[name].get("detectors")),
        )
        for name in lenient_scores
    }

    # An unassessed dimension is listed so the review queue can see it is still
    # unscored, but it holds no evidence, so it must not carry weight into the
    # score: weight is what the health aggregation reads (M10). Both channels
    # carry their own detector payload, and the aggregate re-reads whichever one
    # the requested score key belongs to, so both have to be neutralized.
    for data in state["dimension_scores"].values():
        if not _unscored_subjective_dimension(data):
            continue
        for detectors_key in ("detectors", "strict_detectors"):
            detectors = data.get(detectors_key)
            if not isinstance(detectors, dict):
                continue
            meta = detectors.get("subjective_assessment")
            if isinstance(meta, dict):
                meta["configured_weight"] = 0.0

    carried_forward_names: set[str] = set()
    for dim_name, prev_data in prev_dim_scores.items():
        if dim_name in state["dimension_scores"]:
            continue
        if not isinstance(prev_data, dict):
            continue
        if "subjective_assessment" in _detector_payload(prev_data.get("detectors")):
            continue
        state["dimension_scores"][dim_name] = _carried_forward_dimension(prev_data)
        carried_forward_names.add(dim_name)

    # A carried-forward dimension was not measured this scan, so this scan's
    # coverage metadata must not be projected onto it: it was listed among the
    # dimensions this scan actually measured. ``_carried_forward_dimension``
    # strips the inherited metadata; this call keeps the carried names out of
    # the projection entirely.
    _apply_scan_coverage_to_dimension_scores(
        state,
        dimension_scores={
            name: data
            for name, data in state["dimension_scores"].items()
            if name not in carried_forward_names
        },
    )
    state.update(_aggregate_scores(state["dimension_scores"]))

def _coerce_potential(value: object) -> int:
    """Read a persisted detector potential as a non-negative int.

    The value is persisted input, so it can be any JSON value.  ``coerce_count``
    is the codebase's one count rule — the same reader ``merge_potentials``,
    ``_carried_forward_checks`` and ``_dimension_checks`` use on this field —
    so a non-finite float (``NaN``/``Infinity``), a negative or an unreadable
    value reads as absent instead of raising ``ValueError``/``OverflowError``.
    """
    return coerce_count(value) or 0

def rebuild_strict_dimension_payload(
    state: StateModel,
    dim_data: dict,
) -> dict | None:
    """Recompute one dimension's strict count and detector stats from findings.

    State written before ``strict_failing``/``strict_detectors`` were persisted
    carries only the lenient channel, and the strict count cannot be derived
    from it: a wontfixed finding fails strict and passes lenient. The focus line
    needs both channels in the same mode, so the strict side is rebuilt from the
    findings themselves.

    The result is only trusted when it reproduces the stored strict score. A
    dimension payload that does not belong to this state (or that was scored
    with inputs this rebuild cannot see) returns ``None`` and the caller keeps
    whatever channel it already has.

    Both the rebuilt score and the stored one are compared under the one
    rounding convention (``base.rounding.display_score``), the same one the
    writer applied when it stored the score. Comparing through plain
    ``round(x, 1)`` defeated the trust check exactly where it matters: a raw
    99.97 and a stored ``round(99.97, 1) == 100.0`` agreed, so the rebuild
    blessed a "perfect" strict score the measurement never reached — and a
    payload honestly stored as 99.9 was refused because the rebuild computed
    100.0 for it. ``display_score`` is idempotent on already-rounded values,
    so every state written under the current convention behaves identically.
    """
    detectors = dim_data.get("detectors")
    if not isinstance(detectors, dict) or not detectors:
        return None
    stored_strict = dim_data.get("strict")
    if isinstance(stored_strict, bool) or not isinstance(stored_strict, (int, float)):
        return None

    issues = path_scoped_issues(work_items_of(state), scan_path_of(state))
    if not issues:
        return None

    rebuilt: dict[str, dict] = {}
    total_failing = 0
    total_weighted = 0.0
    total_checks = 0
    for detector, meta in detectors.items():
        if not isinstance(meta, dict):
            continue
        potential = _coerce_potential(meta.get("potential"))
        if potential <= 0:
            continue
        pass_rate, failing, weighted = detector_stats_by_mode(
            detector,
            issues,
            potential,
        )["strict"]
        rebuilt[detector] = {
            "potential": potential,
            "pass_rate": pass_rate,
            "failing": failing,
            "weighted_failures": weighted,
        }
        total_failing += failing
        total_weighted += weighted
        total_checks += potential

    if total_checks <= 0:
        return None
    score = display_score(
        max(0.0, (total_checks - total_weighted) / total_checks) * 100
    )
    if score != display_score(float(stored_strict)):
        return None
    return {
        "score": score,
        "failing": total_failing,
        "detectors": rebuilt,
    }

def _active_findings_by_detector(issues: dict) -> dict[str, tuple[int, int]]:
    """Count findings that need a denominator and the distinct files they span.

    Returns ``{detector: (finding_count, distinct_file_count)}``.

    A finding is counted when it fails in *any* scored mode. ``strict`` counts
    ``wontfix`` and ``auto_resolved`` as failures, so keying on
    ``resolved_statuses()`` alone dropped wontfix-only detectors from the
    synthesis entirely: their failures scored nothing and the strict score rose
    as findings were wontfixed (M11).

    Zone policy is the detector's own: the same ``excluded_zones`` filter that
    ``detection._file_based_failures_by_mode`` applies to the numerator is
    applied here, so a detector whose findings all live in test/vendor zones
    gets no synthesized denominator instead of a denominator with zero failures
    — a 100% pass rate that diluted its sibling detectors (M12).

    Detectors in ``SCORING_EXCLUDED_DETECTORS`` are skipped: they stay queue
    visible but are deliberately unscored, so a missing denominator for them is
    not a scoring defect and must not be reported as one.
    """
    findings: dict[str, int] = {}
    files: dict[str, set[str]] = {}
    for issue in issues.values():
        if issue.get("suppressed"):
            continue
        detector = issue.get("detector")
        if not isinstance(detector, str) or not detector:
            continue
        if is_scoring_excluded_detector(detector):
            continue
        if issue_scoring_zone(issue) in detector_policy(detector).excluded_zones:
            continue
        if not any(is_failure(issue, mode) for mode in _SYNTHESIS_MODES):
            continue
        findings[detector] = findings.get(detector, 0) + 1
        files.setdefault(detector, set()).add(str(issue.get("file", "")))
    return {
        detector: (count, len(files.get(detector, ())))
        for detector, count in findings.items()
    }

def _loc_weight_denominator(detector: str, issues: dict) -> int | None:
    """Synthesize a loc-weight denominator, or ``None`` when there is nothing to score.

    The numerator (``_file_based_failures_by_mode``) charges each finding the
    file's loc weight via ``detection._loc_file_weight``. When every counted
    finding charges zero there is no failing evidence to divide, and any
    positive denominator could only fabricate a 100% pass rate: the same false
    perfect the zone guard (M12) refuses. ``None`` abstains instead, leaving
    the detector unscored, which is the honest read of findings that
    contribute nothing to the score in either direction.
    """
    policy = detector_policy(detector)
    mode_failures = _file_based_failures_by_mode(detector, issues, policy)
    if not any(mode_failures[mode][1] > 0 for mode in _SYNTHESIS_MODES):
        return None
    weight_by_file: dict[str, float] = {}
    for issue in _iter_scoring_candidates(
        detector, issues, policy.excluded_zones
    ):
        if not any(is_failure(issue, mode) for mode in _SYNTHESIS_MODES):
            continue
        detail = _detail_mapping(issue)
        weight = _loc_file_weight(detail)
        file_key = str(issue.get("file", ""))
        # An aggregate finding (``untested_tail_rollup``) stands for many files:
        # sum its weight like the numerator's cap does, so two languages'
        # rollups on the shared "." key both count.
        if _charges_many_files(issue):
            weight_by_file[file_key] = weight_by_file.get(file_key, 0.0) + weight
        else:
            weight_by_file[file_key] = max(
                weight_by_file.get(file_key, 0.0), weight
            )
    # max(1, ...): a corrupt sub-unit loc_weight (e.g. 0.4, no loc) leaves a
    # positive numerator but rounds the denominator to 0, which would drop the
    # failing finding — the exact disappearance synthesis exists to prevent.
    return max(1, round(sum(weight_by_file.values())))

def _synthesize_denominators(
    merged: dict[str, int],
    issues: dict,
) -> tuple[dict[str, int], dict[str, int]]:
    """Give a detector with findings but no denominator a conservative one.

    ``compute_score_bundle`` skips any detector whose potential is ``<= 0``
    (``results/core.py:60-62``), so a detector that reports findings but never
    reports how many checks it ran contributes *nothing* to the score — the
    failure silently disappears and the score rises.

    The substituted denominator is a lower bound on the checks that ran, in the
    detector's own unit, which is what makes the reading defensible:

    * check-based detectors: one denominator unit per counted finding. The
      denominator is therefore a lower bound on the checks that ran, so the
      resulting pass rate is a *lower* bound on the true one (pessimistic):
      ``1 - weighted/counted_findings`` can only sit below the real
      ``1 - weighted/checks_ran``, because the checks that ran are never fewer
      than the findings they produced. It is **not**
      generally 0%: the numerator is the confidence-weighted failure sum
      (``_issue_weight``: 1.0 for high, 0.7 for medium and for an absent
      confidence, 0.3 for low), so ``N`` findings of weight ``w`` score
      ``1 - mean(w)`` — 0% only when every finding is high-confidence, 30% at
      the default, 70% for low-confidence findings. This is the same discount
      the numerator gets everywhere else, so the synthesizer must not bypass
      it. The guarantee that holds for every ``w > 0`` is the one that
      matters: the detector can never report a perfect 100 while it has open
      findings. (``_state/schema_types.ScoringIntegrity`` restates this claim
      and is kept in step with it.)
    * file-based detectors (``DetectorScoringPolicy.file_based``): the
      denominator is the number of *distinct files* carrying a counted finding
      — the unit every file-based detector publishes its own potential in (a
      phase reports the files it scanned, not the findings it made) and the
      unit its numerator is capped in (``_file_based_failures_by_mode`` caps
      each file at ``_FILE_CAP_*``). Substituting the raw finding count would
      mix units: it would divide a capped per-file sum by a finding count. The
      rate is therefore a *lower* bound on the true one (pessimistic) and is
      not necessarily 0%.
    * loc-weighted file-based detectors (``DetectorScoringPolicy.use_loc_weight``,
      e.g. ``test_coverage``) are the one class charged in a loc unit: a file
      count divides their loc-weighted numerator, so they use
      ``_loc_weight_denominator`` instead — the sum of each finding-file's real
      loc weight (``detection._loc_file_weight``), the same unit the detector's
      own potential is counted in. No other file-based detector may take that
      branch: none of them weights its numerator by loc, so a loc denominator
      would divide a per-file sum by a file-cost figure and read *optimistic* —
      the one direction this substitution must never move.

    "Counted finding" means a finding that fails in lenient or strict mode and
    sits in a zone the detector scores — the same numerator rules the score
    itself uses, so a denominator is never synthesized from findings that
    contribute nothing. Either way the detector stops scoring a perfect 100
    with open findings, and the substitution is recorded in
    ``state["scoring_integrity"]``.
    """

    synthesized: dict[str, int] = {}
    for detector, (finding_count, file_count) in _active_findings_by_detector(
        issues
    ).items():
        if merged.get(detector, 0) > 0:
            continue
        policy = detector_policy(detector)
        if policy.use_loc_weight:
            # A ``None`` abstains: findings that charge nothing cannot support
            # a fabricated perfect score either, so the detector stays unscored.
            denominator = _loc_weight_denominator(detector, issues)
            if denominator is None:
                continue
        else:
            denominator = file_count if policy.file_based else finding_count
        merged[detector] = denominator
        synthesized[detector] = denominator
    return merged, synthesized

def _reset_scoring_integrity(state: StateModel) -> None:
    """Clear a degradation record left behind by an earlier scan.

    ``_update_objective_health`` returns before it rewrites the record when the
    state carries no potentials (or no usable ones), so without this reset a
    single degraded scan leaves ``degraded: True`` on every later state that has
    no denominators to check — a permanent warning about a scan that is no
    longer being scored.
    """
    state["scoring_integrity"] = {
        "degraded": False,
        "unscored_detectors": {},
        "reason": "",
    }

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
    carried: dict[str, dict] = {}
    for name, data in prior.items():
        if not isinstance(data, dict):
            continue
        # Subjective rows are not carried by the objective path: whether one
        # still holds a measurement is the assessment store's answer, so the
        # caller republishes the measured ones (``_publish_nothing_measured``)
        # and this loop stays about the detector evidence of a prior scan.
        if "subjective_assessment" in _detector_payload(data.get("detectors")):
            continue
        carried[name] = _carried_forward_dimension(data)
    if not carried:
        return False
    state["dimension_scores"] = carried
    state.update(_aggregate_scores(carried))
    return True

def _subjective_dimension_assessment_key(name: str, data: dict) -> str:
    """The ``subjective_assessments`` key a published dimension entry came from."""
    meta = coerce_mapping(
        coerce_mapping(data.get("detectors")).get("subjective_assessment")
    )
    key = meta.get("dimension_key")
    if isinstance(key, str) and key.strip():
        return _normalize_dimension_key(key)
    # A row written before the detector payload carried its key has only the
    # display name, and slugifying that is wrong for most of the catalog:
    # "High elegance" is ``high_level_elegance``, "Contracts" is
    # ``contract_coherence``. A slug that matches no payload made a retracted
    # measurement read as one the state still holds.
    display_name = " ".join(name.lower().split())
    for dimension_key, display in DISPLAY_NAMES.items():
        if " ".join(display.lower().split()) == display_name:
            return dimension_key
    return _normalize_dimension_key(name)

def _drop_unmeasured_subjective_dimensions(state: StateModel) -> bool:
    """Stop publishing subjective measurements the state no longer holds.

    The abstain branches below keep the previous scan's ``dimension_scores``
    because this scan measured nothing that could replace them. A subjective
    entry is different: its evidence is the ``subjective_assessments`` payload,
    which can be reset between scans (``--reset-subjective``, or the scan a
    provisional override promised to expire on). Republishing the old number
    reported a measurement the state had retracted, and it masked the reset in
    ``engine._plan.policy.stale.current_unscored_ids``: that reader takes a real
    score from *either* source, so a stale ``dimension_scores`` entry kept the
    dimension out of the review queue forever.

    Only the published row is retracted; the payload keeps its judgment and
    provenance so a later import can measure the dimension again. The aggregate
    is left alone because whatever survives is republished by
    ``_publish_nothing_measured``: aggregating here would count a row before it
    had been re-marked, and aggregating over nothing but placeholder rows claims
    100.
    """
    dimensions = coerce_mapping(state.get("dimension_scores"))
    assessments = coerce_mapping(state.get("subjective_assessments"))
    dropped = False
    for name in list(dimensions):
        data = dimensions[name]
        if not isinstance(data, dict):
            continue
        if "subjective_assessment" not in _detector_payload(data.get("detectors")):
            # A mechanical dimension's name can normalize onto a scorecard key;
            # only an entry the subjective path published may be retracted here.
            continue
        payload = assessments.get(
            _subjective_dimension_assessment_key(str(name), data)
        )
        if not _placeholder_assessment(payload):
            # No payload at all is the never-reviewed placeholder a scan writes
            # for every scorecard dimension, and the review queue reads those as
            # still-unscored. Only a payload the state actually retracted may be
            # dropped.
            continue
        del dimensions[name]
        dropped = True
    return dropped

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
        if not isinstance(payload, dict) or _placeholder_assessment(payload):
            continue
        measured[name] = _carried_forward_dimension(data)
    return measured

def _publish_nothing_measured(state: StateModel) -> None:
    """Publish the least-claiming result for a scan that measured nothing.

    In order: retract subjective rows whose assessment no longer holds a
    measurement; re-report prior mechanical dimensions as carried values; a
    state that was never scanned may honestly claim 100; otherwise keep the
    previous aggregate. A still-measured subjective dimension is republished
    alongside the mechanical ones — the objective carry deliberately drops
    subjective rows, and dropping a measurement the store still holds would be
    the same false signal as publishing a retracted one.

    The last case is the only one that leaves a headline without a matching
    breakdown; those dimensions reappear in ``current_unscored_ids``, so the
    score is qualified rather than presented as this scan's measurement.
    """
    _drop_unmeasured_subjective_dimensions(state)
    measured = _measured_subjective_dimensions(state)
    carried = _carry_prior_mechanical_dimensions(state)
    if measured:
        dimensions = coerce_mapping(state.get("dimension_scores"))
        dimensions.update(measured)
        state["dimension_scores"] = dimensions
        state.update(_aggregate_scores(dimensions))
        return
    if carried:
        return
    if _perfect_score_is_honest(state):
        _set_perfect_scores(state)

def _update_objective_health(
    state: StateModel,
    issues: dict,
    *,
    subjective_integrity_target: float | None = None,
) -> None:
    """Compute canonical score tuple from current detector issues/potentials."""
    pots = coerce_mapping(state.get("potentials"))
    if not pots:
        _reset_scoring_integrity(state)
        # No potentials at all: this scan measured nothing, so the prior
        # mechanical scores are the only evidence there is.  Report them as
        # carried values rather than leaving them unmarked (the previous
        # scan's numbers would print as a fresh measurement) or fabricating
        # a perfect score over an empty breakdown.
        _publish_nothing_measured(state)
        return

    merged = merge_potentials(pots)
    if not merged:
        _reset_scoring_integrity(state)
        _publish_nothing_measured(state)
        return

    # A scoring-excluded detector is queue-visible but can never reach a
    # dimension score. Letting one of them decide *whether* the score is
    # computed at all is what turned a lone `stale_wontfix: 3` into a 100 -> 25
    # cliff (M10), so the gate set is filtered to detectors that can
    # contribute before it is used for anything.
    merged = {
        detector: count
        for detector, count in merged.items()
        if not is_scoring_excluded_detector(detector)
    }

    merged, unscored_detectors = _synthesize_denominators(merged, issues)
    state["scoring_integrity"] = {
        "degraded": bool(unscored_detectors),
        "unscored_detectors": dict(unscored_detectors),
        "reason": (
            "detector reported findings without a scan denominator"
            if unscored_detectors
            else ""
        ),
    }

    subjective_assessments = state.get("subjective_assessments") or None
    integrity_target = _normalize_integrity_target(subjective_integrity_target)
    integrity_meta = _subjective_integrity_baseline(integrity_target)
    if subjective_assessments and integrity_target is not None:
        subjective_assessments, integrity_meta = _apply_subjective_integrity_policy(
            subjective_assessments,
            target=integrity_target,
        )
    state["subjective_integrity"] = integrity_meta

    # The gate must be the set that can contribute: a scoring-excluded or
    # dimension-less detector can never move a score, so letting one of them
    # decide *whether* the score is computed turned a lone `stale_wontfix: 3`
    # into a 100 -> 25 cliff (M10).
    has_active_checks = any(
        (count or 0) > 0 and _can_contribute_to_score(detector)
        for detector, count in merged.items()
    )
    scored_assessments, allowed_dimensions = _subjective_pool(
        state,
        subjective_assessments,
    )
    if not has_active_checks and not scored_assessments:
        # Every detector reported a zero denominator: nothing was measured, so
        # 100 would read as a clean bill of health.
        _publish_nothing_measured(state)
        return

    bundle = compute_score_bundle(
        issues,
        merged,
        subjective_assessments=scored_assessments,
        allowed_subjective_dimensions=allowed_dimensions,
    )
    _materialize_dimension_scores(state, bundle)

def recompute_stats(
    state: StateModel,
    scan_path: str | None = None,
    *,
    subjective_integrity_target: float | None = None,
) -> None:
    """Recompute stats and canonical health scores from issues."""
    ensure_state_defaults(state)
    issues = path_scoped_issues(
        work_items_of(state),
        # Persisted input: ``scan_path`` can be any JSON value, and the read
        # path already tolerates it through ``scan_path_of``.  ``.rstrip`` on
        # a non-string raised out of every save path.
        scan_path if isinstance(scan_path, str) else None,
    )
    counters, tier_stats = _count_issues(issues)
    state["stats"] = {
        "total": sum(counters.values()),
        **counters,
        "by_tier": {
            str(tier): tier_counts for tier, tier_counts in sorted(tier_stats.items())
        },
    }
    _update_objective_health(
        state,
        issues,
        subjective_integrity_target=subjective_integrity_target,
    )

__all__ = [
    "_count_issues",
    "_update_objective_health",
    "rebuild_strict_dimension_payload",
    "recompute_stats",
]
