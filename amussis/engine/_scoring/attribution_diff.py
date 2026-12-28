"""Score attribution: the diff half.

Pure comparison of two work-item maps. Everything here is a function of plain
dicts: item snapshots, status transitions, per-detector failing counts and the
bounded delta rows between two count maps. Nothing here scores or renders.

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
``denominator_movement`` / the scope bucket, never in ``resolved_findings``."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from amussis.base.coercions import coerce_mapping, coerce_number
from amussis.base.enums import Status
from amussis.engine._scoring.detection import issue_scoring_zone, merge_potentials
from amussis.engine._scoring.policy.core import (
    ATTESTED_RESOLUTION_STATUSES,
    ScoreMode,
    VERIFIED_RESOLUTION_KINDS,
    detector_policy,
    is_failure,
)
from amussis.engine.contracts.issues import is_scoring_excluded_detector

MAX_DETECTOR_ROWS = 16

# ``scan_absent`` is a verified kind but not a scope departure: the file stayed
# in scope and a confirmed detector simply stopped reporting it, so it counts
# as a resolved finding below, never in the scope bucket.
_SCAN_ABSENT_KIND = "scan_absent"
SCOPE_RESOLUTION_KINDS: frozenset[str] = frozenset(
    (VERIFIED_RESOLUTION_KINDS - {_SCAN_ABSENT_KIND})
    | {"scan_excluded", "scan_out_of_scope"}
)
_UNVERIFIED_SCOPE_KINDS: frozenset[str] = SCOPE_RESOLUTION_KINDS - VERIFIED_RESOLUTION_KINDS

_LEFT_POPULATION = "left_population"


@dataclass(frozen=True)
class DetectorDelta:
    """One detector's movement between two states."""

    before: int
    after: int
    delta: int

    def to_payload(self) -> dict[str, int]:
        return {"before": self.before, "after": self.after, "delta": self.delta}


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
        # Mirror ``_failing_counts``: scoring-excluded pseudo-detectors
        # never reach a dimension score, so their potentials must not
        # surface as denominator movements either.
        if is_scoring_excluded_detector(detector):
            continue
        number = coerce_number(count)
        if number is None or number <= 0:
            continue
        merged[str(detector)] = int(number)
    return merged


def _detector_of(item: Mapping[str, Any]) -> str:
    detector = item.get("detector")
    if isinstance(detector, str) and detector.strip():
        return detector.strip()
    return "unknown"


def _status_of(item: Mapping[str, Any]) -> str:
    status = item.get("status")
    if isinstance(status, str) and status.strip():
        return status.strip()
    return Status.OPEN


def _resolution_kind(item: Mapping[str, Any]) -> str | None:
    kind = item.get("resolution_kind")
    return kind if isinstance(kind, str) and kind else None


def _count_vanished(
    before: Mapping[str, Any] | None,
    mode: ScoreMode,
    scope_by_detector: dict[str, dict[str, int]],
) -> None:
    if before is None or not _scores_as_failure(before, mode):
        return
    detector = _detector_of(before)
    bucket = scope_by_detector.setdefault(detector, {})
    bucket[_LEFT_POPULATION] = bucket.get(_LEFT_POPULATION, 0) + 1


def _is_suppressed_transition(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
) -> bool:
    return not before.get("suppressed") and bool(after.get("suppressed"))


def _is_reopened(before_status: str, after_status: str) -> bool:
    return before_status != Status.OPEN and after_status == Status.OPEN


def _record_status_transition(
    before_status: str,
    after_status: str,
    after: Mapping[str, Any],
    transitions: dict[tuple[str, str], int],
) -> None:
    if before_status == after_status:
        return
    target = _transition_target(after)
    key = (before_status, target)
    transitions[key] = transitions.get(key, 0) + 1


def _record_scope_departure(
    detector: str,
    scope_kind: str,
    scope_by_detector: dict[str, dict[str, int]],
) -> None:
    bucket = scope_by_detector.setdefault(detector, {})
    bucket[scope_kind] = bucket.get(scope_kind, 0) + 1


def _classify_existing_pair(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    mode: ScoreMode,
    transitions: dict[tuple[str, str], int],
    scope_by_detector: dict[str, dict[str, int]],
    vanished_by_detector: dict[str, int],
    verified_by_detector: dict[str, int],
) -> tuple[int, int, int]:
    before_status = _status_of(before)
    after_status = _status_of(after)
    suppressed = int(_is_suppressed_transition(before, after))
    _record_status_transition(before_status, after_status, after, transitions)
    reopened = int(_is_reopened(before_status, after_status))

    if not _scores_as_failure(before, mode) or is_failure(after, mode):
        return 0, reopened, suppressed
    detector = _detector_of(after)
    scope_kind = _resolution_kind(after)
    if scope_kind in SCOPE_RESOLUTION_KINDS:
        _record_scope_departure(detector, scope_kind, scope_by_detector)
        return 0, reopened, suppressed
    if after_status == Status.AUTO_RESOLVED and scope_kind is None:
        vanished_by_detector[detector] = vanished_by_detector.get(detector, 0) + 1
    else:
        verified_by_detector[detector] = verified_by_detector.get(detector, 0) + 1
    return 1, reopened, suppressed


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
            _count_vanished(before_items.get(issue_id), mode, scope_by_detector)
            continue
        before = before_items.get(issue_id)
        if before is None:
            if mode != "lenient" or not after.get("suppressed"):
                new_findings += 1
            continue
        resolved_delta, reopened_delta, suppressed_delta = _classify_existing_pair(
            before,
            after,
            mode,
            transitions,
            scope_by_detector,
            vanished_by_detector,
            verified_by_detector,
        )
        resolved_findings += resolved_delta
        reopened += reopened_delta
        suppressed += suppressed_delta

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
        corroborated = not is_failure(item, "verified_strict")
        return f"{status}_verified" if corroborated else f"{status}_unverified"
    if status == Status.AUTO_RESOLVED:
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
    dimension: suppressed findings are excluded only in lenient mode, while
    scoring-excluded detectors and zone-excluded findings never count, and
    the status decision is ``is_failure`` and nothing else. One predicate
    for every count in this module keeps a scope bucket from naming findings
    the score never charged.
    """
    if mode == "lenient" and item.get("suppressed"):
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

    Suppressed findings count only outside lenient mode; zone-excluded
    findings and scoring-excluded detectors never reach a dimension score,
    so counting them here would name movements the score did not have.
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
