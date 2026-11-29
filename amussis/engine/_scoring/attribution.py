"""Score attribution: explain why the score moved between two scans.

A pure diff of two work-item maps plus their detector potentials. Nothing here
persists, renders, or re-derives scoring: every failure decision goes through
:func:`~amussis.engine._scoring.policy.core.is_failure`, and the score pair
is computed by the same bundle the persisted score uses, so attribution cannot
disagree with the number it explains. When the caller supplies the persisted
endpoints and ``dimension_scores`` maps, the pair *is* those endpoints and the
persisted mechanical rows seed the dimension skeleton: a partial scan carries
dimensions it did not measure (``--skip-slow``, ``--profile ci``), and the
explanation must keep their weight rather than renormalize the pool.

Channel
-------
The score pair is the *mechanical* channel of ``mode``. With ``mode="lenient"``
it is exactly the persisted ``objective_score``; the merge persists that mode
because it is the channel in which a finding that stops being reported moves
the score at all. ``strict`` deliberately keeps charging an unverified absence
(``auto_resolved`` with no established reason), so a genuine fix — which a scan
merge can only ever record as an unattested ``auto_resolved`` — produces *no*
strict movement to attribute. Reporting the honest ``auto_resolved_unverified``
transition is the point; pretending strict credited it would be the lie.

Subjective dimensions move on review imports, not scans, and are excluded: a
scan diff that blended them would attribute a reviewer's verdict to a detector.

The measured nuance
-------------------
"A finding stopped being reported" is the only signal most records carry. A
real fix and a scope change are indistinguishable in the persisted item, so
this module never labels a bare absence ``fixed``: transitions split attested
statuses by ``scan_verified`` (``fixed_verified`` / ``fixed_unverified``) and
``auto_resolved`` by whether the record carries an established reason
(``auto_resolved_verified``), a scope stamp without attestation
(``auto_resolved_scope``), or nothing at all
(``auto_resolved_unverified``). A scope-driven resolution is counted in
``denominator_movement`` / the scope bucket, never in ``resolved_findings``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from amussis.base.coercions import coerce_mapping, coerce_number
from amussis.engine._scoring.detection import issue_scoring_zone, merge_potentials
from amussis.engine._scoring.policy.core import (
    ATTESTED_RESOLUTION_STATUSES,
    SCORING_MODES,
    VERIFIED_RESOLUTION_KINDS,
    ScoreMode,
    detector_policy,
    is_failure,
)
from amussis.engine._scoring.results.core import compute_dimension_scores_by_mode
from amussis.engine._scoring.results.health import (
    compute_health_breakdown,
    compute_health_score,
)
from amussis.engine._scoring.state_integration import _synthesize_denominators
from amussis.engine._state.issue_semantics import is_scoring_excluded_detector

__all__ = [
    "DEFAULT_ATTRIBUTION_MODE",
    "DetectorDelta",
    "MAX_DETECTOR_KEY_CHARS",
    "MAX_DETECTOR_ROWS",
    "MAX_REASON_CHARS",
    "MAX_TOP_MOVERS",
    "Mover",
    "ScoreAttribution",
    "compute_score_attribution",
    "scoring_item_snapshot",
]

#: The channel the merge persists. See the module docstring.
DEFAULT_ATTRIBUTION_MODE: ScoreMode = "lenient"

#: Bounded so a 200-detector project cannot grow ``scan_history`` without
#: limit. Each map keeps this many detectors, ranked by absolute effect and
#: tie-broken by absolute delta (then name) so the kept set is deterministic.
MAX_DETECTOR_ROWS = 16
MAX_TOP_MOVERS = 5
MAX_REASON_CHARS = 140
#: Persisted detector labels are capped so crafted state with huge detector
#: names cannot bloat ``scan_history`` (20 retained entries amplify every
#: byte). Real detector names are far shorter; only an attack or a corrupt
#: record ever truncates.
MAX_DETECTOR_KEY_CHARS = 128

#: Resolution kinds that mean the finding left the scan's scope rather than
#: being worked on. ``excluded``/``file_deleted``/``zone_policy`` are the
#: verified kinds; the two ``scan_*`` forms are scope facts without an
#: attestation and still fail strict on purpose.
SCOPE_RESOLUTION_KINDS: frozenset[str] = frozenset(
    VERIFIED_RESOLUTION_KINDS | {"scan_excluded", "scan_out_of_scope"}
)
_UNVERIFIED_SCOPE_KINDS: frozenset[str] = SCOPE_RESOLUTION_KINDS - VERIFIED_RESOLUTION_KINDS

#: Internal bucket for a finding that was failing before and is simply not in
#: the compared map any more (a narrowed scan scope). Not a resolution kind:
#: the record carries no resolution at all.
_LEFT_POPULATION = "left_population"

# Second-order noise floor for a weighted-failure comparison.
_EPSILON = 1e-9

#: A mover is only listed once its effect rounds to a whole point, so
#: ``direction`` and ``effect`` can never disagree in the payload. Smaller
#: movements stay visible in ``failing_delta_by_detector`` and
#: ``denominator_movement``; when nothing reaches a point the single largest
#: movement is listed only if it still rounds to at least one point — a
#: sub-point row would read as ``direction: up`` beside ``effect: 0``.
_MIN_MOVER_POINTS = 0.5


@dataclass(frozen=True)
class DetectorDelta:
    """One detector's movement between two states."""

    before: int
    after: int
    delta: int

    def to_payload(self) -> dict[str, int]:
        return {"before": self.before, "after": self.after, "delta": self.delta}


@dataclass(frozen=True)
class Mover:
    """One detector's contribution to the score movement, in overall points.

    ``kind`` is ``computed`` (failing findings changed), ``denominator`` (the
    detector's denominator moved), or ``scope`` (a scope-driven resolution
    explains the movement).
    """

    detector: str
    direction: str
    effect: int
    reason: str
    kind: str


@dataclass(frozen=True)
class ScoreAttribution:
    """The explanation of one scan's score movement."""

    score_before: float
    score_after: float
    net_delta: float
    failing_delta_by_detector: dict[str, DetectorDelta]
    denominator_movement: dict[str, DetectorDelta]
    transitions: dict[tuple[str, str], int]
    new_findings: int
    resolved_findings: int
    reopened: int
    suppressed: int
    top_movers: tuple[Mover, ...]
    #: Which score channel the pair above is expressed in. Appended after the
    #: frozen contract's fields so positional construction keeps working.
    mode: str = DEFAULT_ATTRIBUTION_MODE
    #: How many detector rows the caps dropped, keyed by map. Empty when
    #: nothing was dropped, so a small project pays nothing for the disclosure.
    truncated: dict[str, int] = field(default_factory=dict)

    def to_payload(self) -> dict[str, Any]:
        """JSON-safe, bounded form for ``scan_history``.

        Transition tuples are flattened to ``"before->after"`` because JSON
        object keys must be strings.

        Detector labels are capped at ``MAX_DETECTOR_KEY_CHARS``.
        """
        payload: dict[str, Any] = {
            "mode": self.mode,
            "score_channel": "mechanical",
            "score_before": self.score_before,
            "score_after": self.score_after,
            "net_delta": self.net_delta,
            # Sorted so a crafted truncation collision keeps a deterministic winner.
            "failing_delta_by_detector": {
                _truncate(detector, MAX_DETECTOR_KEY_CHARS): row.to_payload()
                for detector, row in sorted(self.failing_delta_by_detector.items())
            },
            "denominator_movement": {
                _truncate(detector, MAX_DETECTOR_KEY_CHARS): row.to_payload()
                for detector, row in sorted(self.denominator_movement.items())
            },
            "transitions": {
                f"{before}->{after}": count
                for (before, after), count in sorted(self.transitions.items())
            },
            "new_findings": self.new_findings,
            "resolved_findings": self.resolved_findings,
            "reopened": self.reopened,
            "suppressed": self.suppressed,
            "top_movers": [
                {
                    "detector": _truncate(mover.detector, MAX_DETECTOR_KEY_CHARS),
                    "direction": mover.direction,
                    "effect": mover.effect,
                    "reason": mover.reason,
                    "kind": mover.kind,
                }
                for mover in self.top_movers
            ],
        }
        if self.truncated:
            payload["truncated"] = dict(sorted(self.truncated.items()))
        return payload


def scoring_item_snapshot(items: object) -> dict[str, dict[str, Any]]:
    """Copy the fields scoring reads out of a work-item map.

    ``merge_scan`` mutates its work-item records in place, so the "before"
    side of the diff has to be captured before the merge runs. A full
    ``deepcopy`` would copy ``detail`` payloads nobody scores; this keeps only
    the fields :func:`is_failure`, :func:`detector_stats_by_mode` and the
    dimension aggregation actually read.
    """
    if not isinstance(items, Mapping):
        return {}
    snapshot: dict[str, dict[str, Any]] = {}
    for issue_id, issue in items.items():
        if not isinstance(issue, Mapping):
            continue
        detail = coerce_mapping(issue.get("detail"))
        attestation = coerce_mapping(issue.get("resolution_attestation"))
        snapshot[str(issue_id)] = {
            "detector": _detector_of(issue),
            "status": _status_of(issue),
            "file": issue.get("file", ""),
            "zone": issue.get("zone", "production"),
            "confidence": issue.get("confidence", "medium"),
            "suppressed": bool(issue.get("suppressed")),
            "resolution_kind": issue.get("resolution_kind"),
            "resolution_attestation": {
                "scan_verified": attestation.get("scan_verified") is True,
            },
            "detail": {
                "loc": detail.get("loc"),
                "loc_weight": detail.get("loc_weight"),
                "kind": detail.get("kind"),
            },
        }
    return snapshot


def compute_score_attribution(
    previous_items: object,
    current_items: object,
    previous_potentials: object,
    current_potentials: object,
    mode: str = DEFAULT_ATTRIBUTION_MODE,
    previous_score: object = None,
    *,
    current_score: object = None,
    previous_dimension_scores: object = None,
    current_dimension_scores: object = None,
) -> ScoreAttribution:
    """Explain the score movement between two work-item maps.

    Pure: reads its arguments, mutates nothing, performs no I/O. ``*_items``
    are ``{issue_id: item}`` maps; ``*_potentials`` accept either a merged
    ``{detector: count}`` map or the persisted ``{lang: {detector: count}}``
    shape (each language's counts are summed, as scoring does). Absent or
    malformed input yields an empty attribution, never a ``KeyError``.

    ``previous_score`` is the score the state carried into this diff. It is
    only consulted when the previous side measured nothing (no usable
    potentials) and the score was therefore carried rather than recomputed: a
    later scan must not read that carry as a jump from the unscanned default
    of 100. When the previous side did measure, the derived pair stands and
    this argument is ignored.

    ``current_score`` is the endpoint the state published for this scan. When
    it is supplied alongside a readable ``previous_score``, the pair *is*
    ``(previous_score, current_score)``: the merge owns the carry rule, and
    attribution must describe the numbers the state recorded rather than
    re-derive them. Supplying ``previous_score`` alone keeps the unmeasured-
    endpoint rule above.

    ``previous_dimension_scores``/``current_dimension_scores`` are the
    persisted ``dimension_scores`` maps from before and after the merge. The
    lenient channel seeds its dimension skeleton with their mechanical rows, so
    a dimension this scan did not measure stays in the pool at the weight
    persisted scoring gave it — the merge's materialize step carries skipped
    dimensions by design — instead of silently renormalizing every remaining
    dimension. A derived row wins where both exist because it carries the
    per-detector decomposition. The other modes ignore the maps:
    ``objective_score`` is the lenient mechanical pool, so a lenient row cannot
    stand in for a strict one.
    """
    before_items = _items(previous_items)
    after_items = _items(current_items)
    before_potentials = _potentials(previous_potentials)
    after_potentials = _potentials(current_potentials)
    score_mode = _score_mode(mode)
    carried = _score_baseline(previous_score)

    (
        transitions,
        new_findings,
        resolved_findings,
        reopened,
        suppressed,
        scope_by_detector,
        vanished_by_detector,
        verified_by_detector,
    ) = _classify(before_items, after_items, score_mode)

    failing_rows = _delta_rows(
        _failing_counts(before_items, score_mode),
        _failing_counts(after_items, score_mode),
    )
    denominator_rows = _delta_rows(before_potentials, after_potentials)

    before_dimensions = _channel_dimensions(before_items, before_potentials)
    after_dimensions = _channel_dimensions(after_items, after_potentials)
    before_mechanical = _seed_from_persisted(
        _persisted_dimensions(previous_dimension_scores, score_mode),
        before_dimensions[score_mode],
    )
    after_mechanical = _seed_from_persisted(
        _persisted_dimensions(current_dimension_scores, score_mode),
        after_dimensions[score_mode],
    )
    published_after = _score_baseline(current_score)
    if carried is not None and published_after is not None:
        score_before, score_after = float(carried), float(published_after)
    else:
        score_before, score_after = _score_pair(
            before_mechanical,
            after_mechanical,
            carried,
        )

    effects = _movement_effects(before_mechanical, after_mechanical)
    movers = _top_movers(
        effects=effects,
        failing_rows=failing_rows,
        denominator_rows=denominator_rows,
        before_dimensions=before_mechanical,
        after_dimensions=after_mechanical,
        before_potentials=before_potentials,
        after_potentials=after_potentials,
        scope_by_detector=scope_by_detector,
        vanished_by_detector=vanished_by_detector,
        verified_by_detector=verified_by_detector,
        score_moved=score_before != score_after,
    )
    bounded_failing, dropped_failing = _bounded_rows(failing_rows, effects)
    bounded_denominator, dropped_denominator = _bounded_rows(denominator_rows, effects)

    return ScoreAttribution(
        score_before=score_before,
        score_after=score_after,
        net_delta=round(score_after - score_before, 1),
        failing_delta_by_detector=bounded_failing,
        denominator_movement=bounded_denominator,
        transitions=transitions,
        new_findings=new_findings,
        resolved_findings=resolved_findings,
        reopened=reopened,
        suppressed=suppressed,
        top_movers=movers,
        mode=score_mode,
        truncated={
            key: value
            for key, value in (
                ("failing_detectors", dropped_failing),
                ("denominator_detectors", dropped_denominator),
            )
            if value
        },
    )


# ---------------------------------------------------------------------------
# Input coercion (persisted input is untrusted)
# ---------------------------------------------------------------------------


def _items(items: object) -> dict[str, Mapping[str, Any]]:
    if not isinstance(items, Mapping):
        return {}
    return {str(key): value for key, value in items.items() if isinstance(value, Mapping)}


def _potentials(potentials: object) -> dict[str, int]:
    if not isinstance(potentials, Mapping):
        return {}
    raw: Mapping[Any, Any] = potentials
    if any(isinstance(value, Mapping) for value in raw.values()):
        raw = merge_potentials(dict(raw))
    merged: dict[str, int] = {}
    for detector, count in raw.items():
        number = coerce_number(count)
        if number is None or number <= 0:
            # An unreadable or non-positive denominator is absent, not zero-
            # and-clean: it cannot divide anything.
            continue
        merged[str(detector)] = int(number)
    return merged


def _score_baseline(value: object) -> float | None:
    """Coerce a caller-supplied carried score; unreadable is absent."""
    if isinstance(value, bool):
        return None
    number = coerce_number(value)
    return None if number is None else float(number)


def _score_mode(mode: object) -> ScoreMode:
    if isinstance(mode, str) and mode in SCORING_MODES:
        return mode  # type: ignore[return-value]
    return DEFAULT_ATTRIBUTION_MODE


def _detector_of(item: Mapping[str, Any]) -> str:
    detector = item.get("detector")
    if isinstance(detector, str) and detector.strip():
        return detector.strip()
    return "unknown"


def _status_of(item: Mapping[str, Any]) -> str:
    status = item.get("status")
    if isinstance(status, str) and status.strip():
        return status.strip()
    return "open"


def _resolution_kind(item: Mapping[str, Any]) -> str | None:
    kind = item.get("resolution_kind")
    return kind if isinstance(kind, str) and kind else None


# ---------------------------------------------------------------------------
# Transitions and counts
# ---------------------------------------------------------------------------


def _classify(
    before_items: Mapping[str, Mapping[str, Any]],
    after_items: Mapping[str, Mapping[str, Any]],
    mode: ScoreMode,
) -> tuple[
    dict[tuple[str, str], int],
    int,
    int,
    int,
    int,
    dict[str, dict[str, int]],
    dict[str, int],
    dict[str, int],
]:
    """Diff statuses into transition buckets and the four headline counts.

    ``resolved_findings`` counts findings that left the failing set of *this
    mode* and were not removed by a scope decision. A finding that vanished
    without attestation is counted here (it did leave the failing set in
    ``lenient``) but its transition bucket names it ``unverified`` — the count
    is not a claim that the work was done. A finding that is absent from the
    compared map altogether is a scope departure (``_LEFT_POPULATION``), never
    a resolution: nothing in the state says how it left.
    """
    transitions: dict[tuple[str, str], int] = {}
    new_findings = resolved_findings = reopened = suppressed = 0
    scope_by_detector: dict[str, dict[str, int]] = {}
    vanished_by_detector: dict[str, int] = {}
    verified_by_detector: dict[str, int] = {}

    for issue_id in set(before_items) | set(after_items):
        after = after_items.get(issue_id)
        if after is None:
            # Present before, absent now: the finding is no longer in the map
            # the score was computed over. `merge_scan` never deletes a work
            # item, so in the merge this means the record fell outside the
            # compared scan scope; either way the score lost it without any
            # resolution, which is a scope fact and not work done.
            before = before_items.get(issue_id)
            if before is not None and _scores_as_failure(before, mode):
                detector = _detector_of(before)
                bucket = scope_by_detector.setdefault(detector, {})
                bucket[_LEFT_POPULATION] = bucket.get(_LEFT_POPULATION, 0) + 1
            continue
        before = before_items.get(issue_id)
        detector = _detector_of(after)
        if before is None:
            if not after.get("suppressed"):
                new_findings += 1
            continue

        before_status = _status_of(before)
        after_status = _status_of(after)
        if not before.get("suppressed") and after.get("suppressed"):
            suppressed += 1
        if before_status != after_status:
            target = _transition_target(after)
            transitions[(before_status, target)] = (
                transitions.get((before_status, target), 0) + 1
            )
        if before_status != "open" and after_status == "open":
            reopened += 1

        # The before side is the charged set: a suppressed, scoring-excluded or
        # zone-excluded finding never reached the score, so its later
        # disappearance is not a resolution. The after side stays `is_failure`
        # on purpose: a finding that keeps a failing status but becomes
        # suppressed left the charged set via suppression (counted above), not
        # via work done — the charged-set predicate there would claim a
        # verified resolution that never happened.
        if not _scores_as_failure(before, mode) or is_failure(after, mode):
            continue
        scope_kind = _resolution_kind(after)
        if scope_kind in SCOPE_RESOLUTION_KINDS:
            bucket = scope_by_detector.setdefault(detector, {})
            bucket[scope_kind] = bucket.get(scope_kind, 0) + 1
            continue
        resolved_findings += 1
        if after_status == "auto_resolved" and scope_kind is None:
            vanished_by_detector[detector] = vanished_by_detector.get(detector, 0) + 1
        else:
            verified_by_detector[detector] = verified_by_detector.get(detector, 0) + 1

    return (
        transitions,
        new_findings,
        resolved_findings,
        reopened,
        suppressed,
        scope_by_detector,
        vanished_by_detector,
        verified_by_detector,
    )


def _transition_target(item: Mapping[str, Any]) -> str:
    """The after-token of a status transition, split by the evidence it carries."""
    status = _status_of(item)
    if status in ATTESTED_RESOLUTION_STATUSES:
        # `is_failure` already owns the corroboration rule; a corroborated
        # attested resolution is exactly one that no longer fails
        # `verified_strict`.
        corroborated = not is_failure(item, "verified_strict")
        return f"{status}_verified" if corroborated else f"{status}_unverified"
    if status == "auto_resolved":
        kind = _resolution_kind(item)
        if kind in VERIFIED_RESOLUTION_KINDS:
            return "auto_resolved_verified"
        if kind in _UNVERIFIED_SCOPE_KINDS:
            return "auto_resolved_scope"
        return "auto_resolved_unverified"
    return status


def _scores_as_failure(item: Mapping[str, Any], mode: ScoreMode) -> bool:
    """Whether the score counts this item as a failing finding.

    The same rules the scoring bundle applies before a finding can reach a
    dimension: suppressed findings, scoring-excluded detectors and
    zone-excluded findings never count, and the status decision is
    ``is_failure`` and nothing else. One predicate for every count in this
    module keeps a scope bucket from naming findings the score never charged.
    """
    if item.get("suppressed"):
        return False
    detector = _detector_of(item)
    if is_scoring_excluded_detector(detector):
        return False
    if issue_scoring_zone(item) in detector_policy(detector).excluded_zones:
        return False
    return is_failure(item, mode)


def _failing_counts(
    items: Mapping[str, Mapping[str, Any]],
    mode: ScoreMode,
) -> dict[str, int]:
    """Failing findings per detector, over the population the score counts.

    Suppressed findings, zone-excluded findings and scoring-excluded detectors
    never reach a dimension score, so counting them here would name movements
    the score did not have.
    """
    counts: dict[str, int] = {}
    for item in items.values():
        if not _scores_as_failure(item, mode):
            continue
        detector = _detector_of(item)
        counts[detector] = counts.get(detector, 0) + 1
    return counts


def _delta_rows(
    before: Mapping[str, int],
    after: Mapping[str, int],
) -> dict[str, DetectorDelta]:
    rows: dict[str, DetectorDelta] = {}
    for detector in set(before) | set(after):
        before_count = before.get(detector, 0)
        after_count = after.get(detector, 0)
        if before_count == after_count:
            continue
        rows[detector] = DetectorDelta(
            before=before_count,
            after=after_count,
            delta=after_count - before_count,
        )
    return rows


# ---------------------------------------------------------------------------
# Score channels
# ---------------------------------------------------------------------------


def _channel_dimensions(
    items: Mapping[str, Mapping[str, Any]],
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
    if before is None and after is None:
        return unscanned, unscanned
    if before is None:
        return unscanned, float(after)
    if after is None:
        return float(before), float(before)
    return float(before), float(after)


def _score_or_none(dimensions: Mapping[str, dict]) -> float | None:
    if not dimensions:
        return None
    return compute_health_score(dict(dimensions))


# ---------------------------------------------------------------------------
# Per-detector effects
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _DetectorRow:
    dimension: str
    potential: float
    weighted: float
    checks: float


def _detector_rows(dimensions: Mapping[str, dict]) -> dict[str, _DetectorRow]:
    rows: dict[str, _DetectorRow] = {}
    for name, dimension in dimensions.items():
        checks = coerce_number(coerce_mapping(dimension).get("checks"))
        check_count = float(checks) if checks is not None and checks > 0 else 0.0
        for detector, meta in coerce_mapping(
            coerce_mapping(dimension).get("detectors")
        ).items():
            if not isinstance(meta, Mapping):
                continue
            potential = coerce_number(meta.get("potential"))
            weighted = coerce_number(meta.get("weighted_failures"))
            rows[str(detector)] = _DetectorRow(
                dimension=str(name),
                potential=float(potential) if potential is not None else 0.0,
                weighted=float(weighted) if weighted is not None else 0.0,
                checks=check_count,
            )
    return rows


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

    The dimension score is ``100 * (checks - weighted) / checks``. Its change is
    decomposed exactly, per detector, as

        numerator    = -(weighted_after - weighted_before) / checks_before
        denominator  =  weighted_after * (1/checks_before - 1/checks_after)

    (the sequential split: numerator first, then the denominator at the after
    weight, so the two terms sum to the true dimension delta). The result is
    projected through the dimension's ``overall_per_point``.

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
        checks_before = before.checks if before else 0.0
        checks_after = after.checks if after else 0.0
        weighted_before = before.weighted if before else 0.0
        weighted_after = after.weighted if after else 0.0
        reference = checks_before if checks_before > 0 else checks_after
        points = 0.0
        if reference > 0:
            points -= (weighted_after - weighted_before) / reference * 100.0
        if checks_before > 0 and checks_after > 0 and checks_before != checks_after:
            points += weighted_after * (1.0 / checks_before - 1.0 / checks_after) * 100.0
        dimension_points[detector] = points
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


def _dimension_scores(dimensions: Mapping[str, dict]) -> dict[str, float]:
    scores: dict[str, float] = {}
    for name, dimension in dimensions.items():
        score = coerce_number(coerce_mapping(dimension).get("score"))
        if score is not None:
            scores[str(name)] = float(score)
    return scores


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


# ---------------------------------------------------------------------------
# Movers
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Signal:
    detector: str
    failing_before: int
    failing_after: int
    potential_before: int
    potential_after: int
    weighted_before: float
    weighted_after: float
    effect: float
    scope_kinds: dict[str, int] = field(default_factory=dict)
    vanished: int = 0
    verified: int = 0


def _top_movers(
    *,
    effects: Mapping[str, float],
    failing_rows: Mapping[str, DetectorDelta],
    denominator_rows: Mapping[str, DetectorDelta],
    before_dimensions: Mapping[str, dict],
    after_dimensions: Mapping[str, dict],
    before_potentials: Mapping[str, int],
    after_potentials: Mapping[str, int],
    scope_by_detector: Mapping[str, Mapping[str, int]],
    vanished_by_detector: Mapping[str, int],
    verified_by_detector: Mapping[str, int],
    score_moved: bool,
) -> tuple[Mover, ...]:
    before_rows = _detector_rows(before_dimensions)
    after_rows = _detector_rows(after_dimensions)
    movements: list[_Signal] = []
    for detector in (
        set(effects)
        | set(failing_rows)
        | set(denominator_rows)
        | set(before_rows)
        | set(after_rows)
    ):
        failing = failing_rows.get(detector)
        failing_before = failing.before if failing else 0
        failing_after = failing.after if failing else 0
        denominator = denominator_rows.get(detector)
        potential_before = (
            denominator.before
            if denominator
            else before_potentials.get(detector, 0)
        )
        potential_after = (
            denominator.after if denominator else after_potentials.get(detector, 0)
        )
        weighted_before = before_rows.get(detector).weighted if detector in before_rows else 0.0
        weighted_after = after_rows.get(detector).weighted if detector in after_rows else 0.0
        effect = effects.get(detector, 0.0)
        moved = (
            failing_before != failing_after
            or potential_before != potential_after
            or abs(weighted_after - weighted_before) > _EPSILON
        )
        if not moved:
            continue
        movements.append(
            _Signal(
                detector=detector,
                failing_before=failing_before,
                failing_after=failing_after,
                potential_before=potential_before,
                potential_after=potential_after,
                weighted_before=weighted_before,
                weighted_after=weighted_after,
                effect=effect,
                scope_kinds=dict(scope_by_detector.get(detector, {})),
                vanished=vanished_by_detector.get(detector, 0),
                verified=verified_by_detector.get(detector, 0),
            )
        )
    movements.sort(
        key=lambda signal: (
            -abs(signal.effect),
            -abs(signal.failing_after - signal.failing_before),
            -abs(signal.potential_after - signal.potential_before),
            signal.detector,
        )
    )
    if not score_moved:
        # The displayed score did not move; naming contributors would invent a
        # movement the reader cannot see.
        return ()
    ranked = [
        signal for signal in movements if abs(signal.effect) >= _MIN_MOVER_POINTS
    ]
    if ranked:
        selected = ranked[:MAX_TOP_MOVERS]
    else:
        # Every movement is smaller than half a point. Name the largest one
        # rather than reporting no explanation at all — but only when it still
        # reads as a point: `effect: 0` beside `direction: up` would be a
        # contradiction, and a sub-point movement is already visible in the
        # bounded rows.
        selected = [
            signal for signal in movements if _round_points(signal.effect) != 0
        ][:1]
    return tuple(
        Mover(
            detector=signal.detector,
            direction="up" if signal.effect > 0 else "down",
            effect=_round_points(signal.effect),
            reason=_reason(signal),
            kind=_mover_kind(signal),
        )
        for signal in selected
    )


def _mover_kind(signal: _Signal) -> str:
    if signal.scope_kinds:
        return "scope"
    if signal.potential_after != signal.potential_before:
        return "denominator"
    return "computed"


def _reason(signal: _Signal) -> str:
    parts: list[str] = []
    if signal.scope_kinds:
        kind, count = max(signal.scope_kinds.items(), key=lambda item: (item[1], item[0]))
        if kind == _LEFT_POPULATION:
            parts.append(f"{count} finding(s) left the scored population")
        else:
            parts.append(f"{count} finding(s) left scan scope ({kind})")
    else:
        delta = signal.failing_after - signal.failing_before
        if delta != 0:
            text = (
                f"{-delta} fewer failing finding(s)"
                if delta < 0
                else f"{delta} more failing finding(s)"
            )
            evidence: list[str] = []
            if signal.verified:
                evidence.append(f"{signal.verified} verified resolution(s)")
            if signal.vanished:
                evidence.append(f"{signal.vanished} vanished without verification")
            if evidence:
                text += " (" + "; ".join(evidence) + ")"
            parts.append(text)
        elif signal.verified:
            parts.append(f"{signal.verified} resolution(s) verified")
    if signal.potential_after != signal.potential_before:
        parts.append(
            f"denominator {signal.potential_before} -> {signal.potential_after}"
        )
    if not parts:
        parts.append("scoring weight changed")
    return _truncate("; ".join(parts), MAX_REASON_CHARS)


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)].rstrip() + "..."


def _round_points(value: float) -> int:
    """Round half away from zero; ``round()`` would round 0.5 to 0."""
    return int(value + 0.5) if value >= 0 else int(value - 0.5)


def _bounded_rows(
    rows: Mapping[str, DetectorDelta],
    effects: Mapping[str, float],
) -> tuple[dict[str, DetectorDelta], int]:
    """Keep the deterministic top rows by absolute effect, then by delta."""
    if len(rows) <= MAX_DETECTOR_ROWS:
        return dict(sorted(rows.items())), 0
    ranked = sorted(
        rows,
        key=lambda detector: (
            -abs(effects.get(detector, 0.0)),
            -abs(rows[detector].delta),
            detector,
        ),
    )
    kept = sorted(ranked[:MAX_DETECTOR_ROWS])
    return {detector: rows[detector] for detector in kept}, len(rows) - MAX_DETECTOR_ROWS
