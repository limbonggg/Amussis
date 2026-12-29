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

The diff lives in :mod:`amussis.engine._scoring.attribution_diff`; the score
math in :mod:`amussis.engine._scoring.attribution_math`."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from amussis.base.coercions import coerce_number
from amussis.engine._scoring.attribution_diff import (
    DetectorDelta as DetectorDelta,
    MAX_DETECTOR_ROWS as MAX_DETECTOR_ROWS,
    _bounded_rows,
    _items,
    _potentials,
    scoring_item_snapshot as scoring_item_snapshot,
)
from amussis.engine._scoring.attribution_helpers import (
    _AttributionDiff,
    _Signal as _Signal,
    _collect_movements,
    _denominator_reason,
    _failing_delta_reason,
    _prepare_attribution_diff,
    _scope_reason,
    _truncated_row_counts,
)
from amussis.engine._scoring.attribution_math import (
    _channel_dimensions,
    _movement_effects,
    _persisted_dimensions,
    _score_pair,
    _seed_from_persisted,
)
from amussis.engine._scoring.policy.core import SCORING_MODES, ScoreMode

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

DEFAULT_ATTRIBUTION_MODE: ScoreMode = "lenient"

MAX_TOP_MOVERS = 5
MAX_REASON_CHARS = 140
MAX_DETECTOR_KEY_CHARS = 128

_MIN_MOVER_POINTS = 0.5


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
    mode: str = DEFAULT_ATTRIBUTION_MODE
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
    diff = _prepare_attribution_diff(
        before_items,
        after_items,
        before_potentials,
        after_potentials,
        score_mode,
    )

    before_mechanical, after_mechanical, score_before, score_after = (
        _attribution_bases(
            before_items,
            after_items,
            before_potentials,
            after_potentials,
            score_mode,
            previous_dimension_scores,
            current_dimension_scores,
            carried,
            current_score,
        )
    )

    effects = _movement_effects(before_mechanical, after_mechanical)
    movers = _attribution_movers(
        effects,
        diff,
        before_mechanical,
        after_mechanical,
        before_potentials,
        after_potentials,
        score_moved=score_before != score_after,
    )
    return _attribution_result(
        score_before=score_before,
        score_after=score_after,
        diff=diff,
        effects=effects,
        movers=movers,
        mode=score_mode,
    )


def _attribution_movers(
    effects: Mapping[str, float],
    diff: _AttributionDiff,
    before_mechanical: Mapping[str, dict],
    after_mechanical: Mapping[str, dict],
    before_potentials: Mapping[str, int],
    after_potentials: Mapping[str, int],
    *,
    score_moved: bool,
) -> tuple[Mover, ...]:
    return _top_movers(
        effects=effects,
        failing_rows=diff.failing_rows,
        denominator_rows=diff.denominator_rows,
        before_dimensions=before_mechanical,
        after_dimensions=after_mechanical,
        before_potentials=before_potentials,
        after_potentials=after_potentials,
        scope_by_detector=diff.scope_by_detector,
        vanished_by_detector=diff.vanished_by_detector,
        verified_by_detector=diff.verified_by_detector,
        score_moved=score_moved,
    )


def _attribution_result(
    *,
    score_before: float,
    score_after: float,
    diff: _AttributionDiff,
    effects: Mapping[str, float],
    movers: tuple[Mover, ...],
    mode: ScoreMode,
) -> ScoreAttribution:
    bounded_failing, dropped_failing = _bounded_rows(diff.failing_rows, effects)
    bounded_denominator, dropped_denominator = _bounded_rows(
        diff.denominator_rows, effects
    )
    return ScoreAttribution(
        score_before=score_before,
        score_after=score_after,
        net_delta=round(score_after - score_before, 1),
        failing_delta_by_detector=bounded_failing,
        denominator_movement=bounded_denominator,
        transitions=diff.transitions,
        new_findings=diff.new_findings,
        resolved_findings=diff.resolved_findings,
        reopened=diff.reopened,
        suppressed=diff.suppressed,
        top_movers=movers,
        mode=mode,
        truncated=_truncated_row_counts(dropped_failing, dropped_denominator),
    )


def _attribution_bases(
    before_items: dict[str, Mapping[str, Any]],
    after_items: dict[str, Mapping[str, Any]],
    before_potentials: Mapping[str, int],
    after_potentials: Mapping[str, int],
    score_mode: ScoreMode,
    previous_dimension_scores: object,
    current_dimension_scores: object,
    carried: float | None,
    current_score: object,
) -> tuple[dict[str, dict], dict[str, dict], float, float]:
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
    return before_mechanical, after_mechanical, score_before, score_after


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


def _selected_movements(
    movements: list[_Signal], *, score_moved: bool
) -> list[_Signal]:
    if not score_moved:
        return []
    ranked = [
        signal for signal in movements if abs(signal.effect) >= _MIN_MOVER_POINTS
    ]
    if ranked:
        return ranked[:MAX_TOP_MOVERS]
    return [
        signal for signal in movements if _round_points(signal.effect) != 0
    ][:1]


def _to_mover(signal: _Signal) -> Mover:
    return Mover(
        detector=signal.detector,
        direction="up" if signal.effect > 0 else "down",
        effect=_round_points(signal.effect),
        reason=_reason(signal),
        kind=_mover_kind(signal),
    )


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
    movements = _collect_movements(
        effects,
        failing_rows,
        denominator_rows,
        before_dimensions,
        after_dimensions,
        before_potentials,
        after_potentials,
        scope_by_detector,
        vanished_by_detector,
        verified_by_detector,
    )
    selected = _selected_movements(movements, score_moved=score_moved)
    return tuple(_to_mover(signal) for signal in selected)


def _mover_kind(signal: _Signal) -> str:
    if signal.scope_kinds:
        return "scope"
    if signal.potential_after != signal.potential_before:
        return "denominator"
    return "computed"


def _reason(signal: _Signal) -> str:
    parts: list[str] = []
    if signal.scope_kinds:
        parts.append(_scope_reason(signal.scope_kinds))
    else:
        failing_reason = _failing_delta_reason(signal)
        if failing_reason is not None:
            parts.append(failing_reason)
    denominator_reason = _denominator_reason(signal)
    if denominator_reason is not None:
        parts.append(denominator_reason)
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
