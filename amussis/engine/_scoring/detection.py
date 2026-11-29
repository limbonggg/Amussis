"""Per-detector scoring calculations."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field

from amussis.base.coercions import coerce_mapping, coerce_number
from amussis.base.scoring_constants import CONFIDENCE_WEIGHTS
from amussis.engine._scoring.policy.core import (
    SCORING_MODES,
    ScoreMode,
    detector_policy,
    is_failure,
)
from amussis.engine._state.issue_semantics import is_scoring_excluded_detector
from amussis.engine._state.schema import Issue
from amussis.engine.detectors.test_coverage.metrics import _loc_weight

# Tiered file-count cap thresholds for non-LOC file-based detectors.
# Controls how many issues per file contribute to the weighted failure sum.
_FILE_CAP_HIGH_THRESHOLD = 6     # issues in file for high cap
_FILE_CAP_MID_THRESHOLD = 3      # issues in file for mid cap
_FILE_CAP_HIGH = 2.0             # cap value at high concentration
_FILE_CAP_MID = 1.5              # cap value at mid concentration
_FILE_CAP_LOW = 1.0              # cap value at low concentration (1-2 issues)


def merge_potentials(potentials_by_lang: dict[str, dict[str, int]]) -> dict[str, int]:
    """Sum potentials across languages per detector.

    ``potentials`` is persisted input, so a per-detector count can be a string,
    ``null``, or a container. A count that is not a number contributes nothing
    (the detector's potential is unknown, not zero-and-clean); a numeric string
    contributes the number it spells.
    """
    merged: dict[str, int] = {}
    for lang_potentials in coerce_mapping(potentials_by_lang).values():
        for detector, count in coerce_mapping(lang_potentials).items():
            number = coerce_number(count)
            if number is None:
                continue
            merged[detector] = merged.get(detector, 0) + int(number)
    return merged


_CONFIDENCE_DEFAULT = CONFIDENCE_WEIGHTS["medium"]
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
    zone = issue.get("zone", "production")
    if not isinstance(zone, str):
        return "production"
    token = zone.strip().lower()
    return token or "production"

def _detail_mapping(issue: Mapping[str, object]) -> Mapping[str, object]:
    """Return the issue's ``detail`` mapping, tolerating JSON ``null``."""
    detail = coerce_mapping(issue.get("detail"))
    return detail if isinstance(detail, Mapping) else {}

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
):
    """Yield in-scope issues for a detector (zone-filtered)."""
    for issue in issues.values():
        if issue.get("suppressed"):
            continue
        if issue.get("detector") != detector:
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
    confidence = issue.get("confidence", "medium")
    if not isinstance(confidence, str):
        return _CONFIDENCE_DEFAULT
    return CONFIDENCE_WEIGHTS.get(confidence, _CONFIDENCE_DEFAULT)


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

    for issue in _iter_scoring_candidates(detector, issues, policy.excluded_zones):
        for mode in SCORING_MODES:
            if not is_failure(issue, mode):
                continue

            weight = _issue_weight(issue, use_loc_weight=policy.use_loc_weight)
            file_key = issue.get("file", "")
            a = accum[mode]
            a.by_file[file_key] = a.by_file.get(file_key, 0.0) + weight
            if policy.use_loc_weight:
                # Max, not first-wins: a file occupies one check whose weight is
                # its loc weight, and findings can disagree (a legacy
                # ``loc_weight: 0.0`` entrypoint beside a fresh ``loc``-bearing
                # one). First-wins made the charge depend on state insertion
                # order and could cap a real finding at 0 — a free pass. Max
                # matches the synthesized denominator (``_loc_file_weight``).
                # An aggregate finding (``_charges_many_files``) already *is*
                # the sum over its files: capping rollups sharing the "." key
                # at max() would drop the smaller language's tail.
                if _charges_many_files(issue):
                    a.file_cap[file_key] = (
                        a.file_cap.get(file_key, 0.0) + weight
                    )
                else:
                    a.file_cap[file_key] = max(
                        a.file_cap.get(file_key, 0.0), weight
                    )
            a.by_file_count[file_key] = a.by_file_count.get(file_key, 0) + 1
            a.issue_count += 1

    out: dict[ScoreMode, tuple[int, float]] = {}
    for mode in SCORING_MODES:
        a = accum[mode]
        if policy.use_loc_weight:
            weighted = sum(
                min(weighted_sum, a.file_cap.get(file_key, weighted_sum))
                for file_key, weighted_sum in a.by_file.items()
            )
        else:
            weighted = sum(
                min(weighted_sum, _file_count_cap(a.by_file_count.get(file_key, 0)))
                for file_key, weighted_sum in a.by_file.items()
            )
        out[mode] = (a.issue_count, weighted)
    return out


def detector_stats_by_mode(
    detector: str,
    issues: dict[str, Issue],
    potential: int,
) -> dict[ScoreMode, tuple[float, int, float]]:
    """Compute (pass_rate, issue_count, weighted_failures) for each score mode."""
    if potential <= 0:
        return {mode: (1.0, 0, 0.0) for mode in SCORING_MODES}

    # Some detectors remain queue-visible but are intentionally excluded from
    # detector-side scoring.
    if is_scoring_excluded_detector(detector):
        return {mode: (1.0, 0, 0.0) for mode in SCORING_MODES}

    policy = detector_policy(detector)

    mode_failures: dict[ScoreMode, tuple[int, float]]
    if policy.file_based:
        mode_failures = _file_based_failures_by_mode(detector, issues, policy)
    else:
        issue_count: dict[ScoreMode, int] = {mode: 0 for mode in SCORING_MODES}
        weighted_failures: dict[ScoreMode, float] = {
            mode: 0.0 for mode in SCORING_MODES
        }

        for issue in _iter_scoring_candidates(
            detector, issues, policy.excluded_zones
        ):
            weight = _issue_weight(issue, use_loc_weight=False)
            for mode in SCORING_MODES:
                if not is_failure(issue, mode):
                    continue
                issue_count[mode] += 1
                weighted_failures[mode] += weight

        mode_failures = {
            mode: (issue_count[mode], weighted_failures[mode]) for mode in SCORING_MODES
        }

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
    "detector_pass_rate",
    "detector_stats_by_mode",
    "merge_potentials",
]
