"""Per-detector scoring calculations."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field

from amussis.engine._scoring.potential_records import (
    _potential_entries,
    _potential_number,
    build_score_evidence,
    complete_detector_ids,
    incomplete_entry_scopes,
    incomplete_only_detector_scopes,
    is_complete_potential,
    normalize_potential_record,
    only_incomplete_potentials,
    potential_value,
    scorable_potentials,
)

from amussis.base.coercions import coerce_mapping, coerce_number
from amussis.base.enums import Confidence
from amussis.base.scoring_constants import CONFIDENCE_WEIGHTS
from amussis.engine.contracts.zones import Zone
from amussis.engine._scoring.policy.core import (
    SCORING_MODES,
    ScoreMode,
    detector_policy,
    is_failure,
)
from amussis.engine.contracts.issues import is_scoring_excluded_detector
from amussis.engine.contracts.issues import Issue
from amussis.engine.detectors.test_coverage.metrics import _loc_weight

_FILE_CAP_HIGH_THRESHOLD = 6
_FILE_CAP_MID_THRESHOLD = 3
_FILE_CAP_HIGH = 2.0
_FILE_CAP_MID = 1.5
_FILE_CAP_LOW = 1.0


def merge_potentials(potentials_by_lang: Mapping[str, object]) -> dict[str, int]:
    """Sum headline potentials across languages per detector.

    ``potentials`` is persisted input, so a per-detector index can be a legacy
    int, a numeric string, or a two-slot record. A record contributes its
    headline ``value`` only. An index that is not a number contributes nothing
    (the detector's potential is unknown, not zero-and-clean); a numeric string
    contributes the number it spells. Both nested per-language maps and flat
    per-detector maps are accepted, and the result is always a plain
    ``dict[str, int]`` — records never leak to terminal consumers.
    """
    merged: dict[str, int] = {}
    for detector, index in _potential_entries(potentials_by_lang):
        number = _potential_number(index)
        if number is None:
            continue
        merged[detector] = merged.get(detector, 0) + int(number)
    return merged


_CONFIDENCE_DEFAULT = CONFIDENCE_WEIGHTS[Confidence.MEDIUM]
_DEFAULT_WEIGHT = 1.0

def issue_scoring_zone(issue: Mapping[str, object]) -> str:
    """Zone token scoring uses for one issue.

    Persisted state is JSON, so ``zone`` can be absent, blank, or a
    non-string. Scoring treats all of those as production, and a non-hashable
    value can no longer break the membership test that decides whether a zone
    is scored. The synthesized denominators use this same function, so the
    numerator and the denominator can never disagree about which zone an
    issue is in.
    """
    zone = issue.get("zone", Zone.PRODUCTION.value)
    if not isinstance(zone, str):
        return Zone.PRODUCTION.value
    token = zone.strip().lower()
    return token or Zone.PRODUCTION.value

def _detail_mapping(issue: Mapping[str, object]) -> Mapping[str, object]:
    """Return the issue's ``detail`` mapping, tolerating JSON ``null``."""
    return coerce_mapping(issue.get("detail"))

def _coerce_weight(value: object) -> float:
    """Coerce a persisted weight to a finite, non-negative float."""
    if isinstance(value, bool):
        return _DEFAULT_WEIGHT
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            return _DEFAULT_WEIGHT
    if not isinstance(value, (int, float)):
        return _DEFAULT_WEIGHT
    weight = float(value)
    if not math.isfinite(weight) or weight < 0.0:
        return _DEFAULT_WEIGHT
    return weight

def _iter_scoring_candidates(
    detector: str,
    issues: dict[str, Issue],
    excluded_zones: frozenset[str],
    *,
    mode: ScoreMode = "lenient",
):
    """Yield in-scope issues for a detector in one score mode.

    Suppressed findings are excluded only from the lenient population.
    Strict populations include them so ``is_failure`` still decides:
    a suppressed open/wontfix finding remains strict debt, and a
    suppressed ``fixed``/``false_positive`` counts until a scan
    corroborates it. Zone policy is mode-independent.
    """
    for issue in issues.values():
        if issue.get("detector") != detector:
            continue
        if mode == "lenient" and issue.get("suppressed"):
            continue
        if issue_scoring_zone(issue) in excluded_zones:
            continue
        yield issue


def _loc_file_weight(detail: Mapping[str, object]) -> float:
    """A scorable file's check weight in the detector's loc-weight unit.

    The numerator and the synthesized denominator must share this unit. The
    file's real ``loc`` wins over the persisted ``loc_weight`` so a
    ``runtime_entrypoint_no_direct_tests`` finding — which carries
    ``loc_weight: 0.0`` yet occupies real checks in the potential — cannot
    read as a free pass; ``loc_weight`` stays the fallback for quality
    findings, which carry no ``loc``, and for a persisted ``loc`` of zero
    (unreadable/corrupt), which must not silence a real ``loc_weight``. An
    unusable value yields the neutral 1.0 the numerator's default assumes.
    """
    loc = coerce_number(detail.get("loc"))
    if loc is not None and loc > 0:
        return _loc_weight(loc)
    return _coerce_weight(detail.get("loc_weight", 1.0))


def _charges_many_files(issue: Mapping[str, object]) -> bool:
    """Whether one issue aggregates the charge of several files.

    ``test_coverage``'s ``untested_tail_rollup`` finding carries the summed
    loc weight of the un-emitted tail on the always-in-scope ``"."`` file
    key. The per-file cap below exists because a file occupies exactly one
    check — many findings for it charge that one check once. A rollup is the
    opposite: one finding that stands for many files, so its cap is the sum
    of the weights rolled into it, not the max of the rollups sharing the
    sentinel key (a polyglot state can hold one per language).
    """
    return _detail_mapping(issue).get("kind") == "untested_tail_rollup"


def _issue_weight(issue: Issue, *, use_loc_weight: bool) -> float:
    """Compute the scoring weight for a single issue.

    Every persisted field here is untrusted: ``detail`` can be JSON ``null``
    (schema ``setdefault`` only fills *missing* keys), ``loc_weight`` can be a
    string, and ``confidence`` can be any JSON value. A malformed weight must
    fall back to the neutral default instead of aborting the scan.
    """
    if use_loc_weight:
        return _loc_file_weight(_detail_mapping(issue))
    confidence: object = issue.get("confidence", "medium")
    if not isinstance(confidence, str):
        return _CONFIDENCE_DEFAULT
    try:
        confidence_key = Confidence(confidence)
    except ValueError:
        return _CONFIDENCE_DEFAULT
    return CONFIDENCE_WEIGHTS.get(confidence_key, _CONFIDENCE_DEFAULT)


def _file_count_cap(issues_in_file: int) -> float:
    """Tiered cap for non-LOC file-based detectors.

    Keeps file-count denominator semantics while preserving concentration signal:
    1-2 issues => _FILE_CAP_LOW, 3-5 => _FILE_CAP_MID, 6+ => _FILE_CAP_HIGH.
    """
    if issues_in_file >= _FILE_CAP_HIGH_THRESHOLD:
        return _FILE_CAP_HIGH
    if issues_in_file >= _FILE_CAP_MID_THRESHOLD:
        return _FILE_CAP_MID
    return _FILE_CAP_LOW


@dataclass
class _ModeAccum:
    """Per-mode accumulator for file-based detector scoring."""

    by_file: dict[str, float] = field(default_factory=dict)
    by_file_count: dict[str, int] = field(default_factory=dict)
    file_cap: dict[str, float] = field(default_factory=dict)
    issue_count: int = 0


def _record_loc_cap(
    accum: _ModeAccum, file_key: str, weight: float, issue: Issue
) -> None:
    if _charges_many_files(issue):
        accum.file_cap[file_key] = accum.file_cap.get(file_key, 0.0) + weight
    else:
        accum.file_cap[file_key] = max(
            accum.file_cap.get(file_key, 0.0), weight
        )


def _record_file_based_issue(
    accum: _ModeAccum, issue: Issue, *, use_loc_weight: bool
) -> None:
    weight = _issue_weight(issue, use_loc_weight=use_loc_weight)
    file_key = issue.get("file", "")
    accum.by_file[file_key] = accum.by_file.get(file_key, 0.0) + weight
    if use_loc_weight:
        _record_loc_cap(accum, file_key, weight, issue)
    accum.by_file_count[file_key] = accum.by_file_count.get(file_key, 0) + 1
    accum.issue_count += 1


def _mode_weighted_total(accum: _ModeAccum, *, use_loc_weight: bool) -> float:
    if use_loc_weight:
        return sum(
            min(total, accum.file_cap.get(file_key, total))
            for file_key, total in accum.by_file.items()
        )
    return sum(
        min(total, _file_count_cap(accum.by_file_count.get(file_key, 0)))
        for file_key, total in accum.by_file.items()
    )


def _non_file_based_failures_by_mode(
    detector: str, issues: dict[str, Issue], policy
) -> dict[ScoreMode, tuple[int, float]]:
    issue_count: dict[ScoreMode, int] = {mode: 0 for mode in SCORING_MODES}
    weighted_failures: dict[ScoreMode, float] = {
        mode: 0.0 for mode in SCORING_MODES
    }
    for mode in SCORING_MODES:
        for issue in _iter_scoring_candidates(
            detector, issues, policy.excluded_zones, mode=mode
        ):
            if not is_failure(issue, mode):
                continue
            weight = _issue_weight(issue, use_loc_weight=False)
            issue_count[mode] += 1
            weighted_failures[mode] += weight
    return {
        mode: (issue_count[mode], weighted_failures[mode]) for mode in SCORING_MODES
    }


def _file_based_failures_by_mode(
    detector: str,
    issues: dict[str, Issue],
    policy,
) -> dict[ScoreMode, tuple[int, float]]:
    """Accumulate weighted failures by score mode for file-based detectors.

    Every finding is charged in the unit this detector's potential is counted
    in — one check, which is one file for file-count detectors and that file's
    loc weight (``min(sqrt(loc), 50)``) for loc-weighted ones — and capped per
    file. A holistic review finding (``detail.holistic``) is charged the same
    way: its 10x weight (``HOLISTIC_MULTIPLIER``) ranks work on the issue list,
    but no denominator here has a holistic unit for a multiple to divide into.
    Charging it 10x once made a single finding consume ten checks out of a pool
    that never held ten of them, zeroing its whole dimension.
    """
    accum: dict[ScoreMode, _ModeAccum] = {mode: _ModeAccum() for mode in SCORING_MODES}

    for mode in SCORING_MODES:
        accum_for_mode = accum[mode]
        for issue in _iter_scoring_candidates(
            detector, issues, policy.excluded_zones, mode=mode
        ):
            if not is_failure(issue, mode):
                continue
            _record_file_based_issue(
                accum_for_mode, issue, use_loc_weight=policy.use_loc_weight
            )

    return {
        mode: (
            accum[mode].issue_count,
            _mode_weighted_total(
                accum[mode], use_loc_weight=policy.use_loc_weight
            ),
        )
        for mode in SCORING_MODES
    }


def detector_stats_by_mode(
    detector: str,
    issues: dict[str, Issue],
    potential: int,
) -> dict[ScoreMode, tuple[float, int, float]]:
    """Compute (pass_rate, issue_count, weighted_failures) for each score mode."""
    if potential <= 0 or is_scoring_excluded_detector(detector):
        return {mode: (1.0, 0, 0.0) for mode in SCORING_MODES}

    policy = detector_policy(detector)

    mode_failures: dict[ScoreMode, tuple[int, float]]
    if policy.file_based:
        mode_failures = _file_based_failures_by_mode(detector, issues, policy)
    else:
        mode_failures = _non_file_based_failures_by_mode(detector, issues, policy)

    out: dict[ScoreMode, tuple[float, int, float]] = {}
    for mode in SCORING_MODES:
        failing, weighted = mode_failures[mode]
        pass_rate = max(0.0, (potential - weighted) / potential)
        out[mode] = (pass_rate, failing, weighted)
    return out


def detector_pass_rate(
    detector: str,
    issues: dict[str, Issue],
    potential: int,
    *,
    strict: bool = False,
) -> tuple[float, int, float]:
    """Pass rate for one detector.

    Returns (pass_rate, issue_count, weighted_failures).
    Zero potential -> (1.0, 0, 0.0).
    """
    mode: ScoreMode = "strict" if strict else "lenient"
    return detector_stats_by_mode(detector, issues, potential)[mode]


__all__ = [
    "build_score_evidence",
    "complete_detector_ids",
    "detector_pass_rate",
    "detector_stats_by_mode",
    "incomplete_entry_scopes",
    "incomplete_only_detector_scopes",
    "is_complete_potential",
    "merge_potentials",
    "normalize_potential_record",
    "only_incomplete_potentials",
    "potential_value",
    "scorable_potentials",
]
