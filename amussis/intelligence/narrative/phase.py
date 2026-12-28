"""Phase detection and milestone computation."""

from __future__ import annotations

from amussis.state_io import StateModel
from amussis.state_scoring import score_snapshot

from ._constants import _history_strict
from amussis.base.coercions import coerce_mapping


def stable_strict_streak(history: list[dict], *, tolerance: float = 0.5) -> int:
    """Return consecutive strict-score entries within tolerance of the current score."""
    if not history:
        return 0
    current = _history_strict(history[-1])
    if current is None:
        return 0
    streak = 0
    for entry in reversed(history):
        value = _history_strict(entry)
        if value is None or abs(value - current) > tolerance:
            break
        streak += 1
    return streak


def _phase_strict(history: list[dict], strict_score: float | None) -> float | None:
    if strict_score is not None:
        return strict_score
    return _history_strict(history[-1])


def _is_regression(history: list[dict]) -> bool:
    prev = _history_strict(history[-2])
    curr = _history_strict(history[-1])
    return prev is not None and curr is not None and curr < prev - 0.5


def _has_early_momentum(history: list[dict]) -> bool:
    if len(history) > 5:
        return False
    first = _history_strict(history[0])
    last = _history_strict(history[-1])
    return first is not None and last is not None and last > first


def _strict_phase(strict: float | None) -> str | None:
    if strict is None:
        return None
    if strict > 93:
        return "maintenance"
    if strict > 80:
        return "refinement"
    return None


def detect_phase(history: list[dict], strict_score: float | None) -> str:
    """Detect project phase from scan history trajectory."""
    if not history or len(history) == 1:
        return "first_scan"
    strict = _phase_strict(history, strict_score)
    if _is_regression(history):
        return "regression"
    if stable_strict_streak(history) >= 3:
        return "stagnation"
    if _has_early_momentum(history):
        return "early_momentum"
    return _strict_phase(strict) or "middle_grind"


def _crossed_threshold_milestone(
    history: list[dict], strict_score: float | None
) -> str | None:
    if len(history) < 2:
        return None
    prev_strict = _history_strict(history[-2])
    if prev_strict is None or strict_score is None:
        return None
    thresholds = ((90, "Crossed 90% strict!"), (80, "Crossed 80% strict!"))
    for threshold, message in thresholds:
        if prev_strict < threshold and strict_score >= threshold:
            return message
    return None


def _tier_total(by_tier: dict, key: str) -> int:
    return sum(coerce_mapping(by_tier.get(key)).values())


def _cleared_tier_milestone(
    by_tier: dict, t1_open: object, t2_open: object
) -> str | None:
    if t1_open == 0 and t2_open == 0:
        total = _tier_total(by_tier, "1") + _tier_total(by_tier, "2")
        if total > 0:
            return "All T1 and T2 items cleared!"
    if t1_open == 0 and _tier_total(by_tier, "1") > 0:
        return "All T1 items cleared!"
    return None


def detect_milestone(
    state: StateModel, _diff: dict | None, history: list[dict],
) -> str | None:
    """Detect notable milestones worth celebrating."""
    strict_score = score_snapshot(state).strict
    stats = coerce_mapping(state.get("stats"))
    by_tier = coerce_mapping(stats.get("by_tier"))
    t1_open = coerce_mapping(by_tier.get("1")).get("open", 0)
    t2_open = coerce_mapping(by_tier.get("2")).get("open", 0)

    milestone = _crossed_threshold_milestone(history, strict_score)
    if milestone is not None:
        return milestone
    milestone = _cleared_tier_milestone(by_tier, t1_open, t2_open)
    if milestone is not None:
        return milestone
    if stats.get("open", 0) == 0 and stats.get("total", 0) > 0:
        return "Zero open issues!"
    return None
