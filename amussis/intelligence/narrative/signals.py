"""Shared narrative signal computation helpers."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal, cast

from amussis.base.coercions import coerce_mapping, coerce_text
from amussis.base.config import (
    DEFAULT_TARGET_STRICT_SCORE,
    MAX_TARGET_STRICT_SCORE,
    MIN_TARGET_STRICT_SCORE,
    ConfigView,
    load_config as _load_config,
)
from amussis.base.discovery.paths import get_project_root
from amussis.base.output.pluralize import pluralize
from amussis.base.rounding import display_score
from amussis.engine.contracts.issues import (
    is_assessment_request,
    is_review_defect_work_item,
)
from amussis.engine.contracts.state_reads import (
    last_scan_for_lang,
    scan_count_total,
    scan_path_of,
    work_items_of,
)
from amussis.engine.state_api import blocking_open_ids
from amussis.intelligence.narrative._constants import STRUCTURAL_MERGE
from amussis.intelligence.narrative.action_models import ActionItem
from amussis.intelligence.narrative.review_staleness import parse_review_timestamp
from amussis.intelligence.narrative.signals_helpers import (
    _badge_recommendation,
    _count_uninvestigated_review,
    _dimension_for_issue,
    _ignore_suppression_flag,
    _readme_mentions_scorecard,
    _resolved_ids_since,
    _temporality_message,
    _wontfix_gap_flag,
)
from amussis.intelligence.narrative.types import (
    BadgeStatus,
    DebtAnalysis,
    PrimaryAction,
    ScoreTemporality,
    StrategyResult,
    RiskFlag,
    StrictTarget,
    VerificationStep,
)
from amussis.engine.contracts.issues import Issue
from amussis.engine.contracts.state_types import StateModel
from amussis.engine.state_api import path_scoped_issues
from amussis.state_scoring import score_snapshot

_RISK_SEVERITY_ORDER = {
    "critical": 0,
    "high": 1,
    "medium": 2,
    "low": 3,
    "info": 4,
}

_HIGH_IGNORE_SUPPRESSION_THRESHOLD = 30.0
_WONTFIX_GAP_THRESHOLD = 1.0


def resolve_target_strict_score(
    config: Mapping[str, Any] | None,
) -> tuple[int, str | None]:
    """Resolve strict-score target from config with bounded fallback."""
    raw_target = DEFAULT_TARGET_STRICT_SCORE
    if isinstance(config, Mapping):
        raw_target = config.get("target_strict_score", DEFAULT_TARGET_STRICT_SCORE)
    try:
        target = int(raw_target)
    except (TypeError, ValueError):
        return (
            int(DEFAULT_TARGET_STRICT_SCORE),
            (
                f"Invalid config `target_strict_score={raw_target!r}`; using "
                f"{DEFAULT_TARGET_STRICT_SCORE}"
            ),
        )
    if target < MIN_TARGET_STRICT_SCORE or target > MAX_TARGET_STRICT_SCORE:
        return (
            int(DEFAULT_TARGET_STRICT_SCORE),
            (
                f"Invalid config `target_strict_score={raw_target!r}`; using "
                f"{DEFAULT_TARGET_STRICT_SCORE}"
            ),
        )
    return target, None


def _terminated_sentence(text: str) -> str:
    """Return *text* with a terminal punctuation mark for sentence joining."""
    cleaned = text.strip()
    if not cleaned:
        return ""
    if cleaned[-1] in ".!?":
        return cleaned
    return f"{cleaned}."


def _strict_target_warning(
    warning: str | None,
    state: Literal["below", "above", "at"],
    blocking: int,
) -> str | None:
    """Join strict-target config and open-blocker warning sentences."""
    warnings = [_terminated_sentence(warning)] if warning else []
    if state in ("at", "above") and blocking > 0:
        verb = "remains" if blocking == 1 else "remain"
        warnings.append(
            _terminated_sentence(
                f"Target met, but {pluralize(blocking, 'open blocker')} {verb}; "
                "resolve before stopping"
            )
        )
    return " ".join(item for item in warnings if item) or None


def compute_strict_target(
    strict_score: float | None,
    config: ConfigView | None,
    *,
    blocking_open: int = 0,
) -> StrictTarget:
    """Build strict-target context for command rendering and agents.

    ``blocking_open`` counts open, unsuppressed tier-4/security work items
    (:func:`count_blocking_open`). The score target alone is a saturated,
    participation-sensitive signal, so a met target with remaining blockers
    keeps its backwards-compatible ``state`` but carries a warning: the stop
    gate is target met AND no blockers.
    """
    target, warning = resolve_target_strict_score(config)
    blocking = max(0, blocking_open)
    if not isinstance(strict_score, int | float):
        return {
            "target": float(target),
            "current": None,
            "gap": None,
            "state": "unavailable",
            "blocking_open": blocking,
            "warning": warning,
        }

    current = display_score(float(strict_score))
    gap = round(float(target) - current, 1)
    state: Literal["below", "above", "at"]
    if gap > 0:
        state = "below"
    elif gap < 0:
        state = "above"
    else:
        state = "at"
    return {
        "target": float(target),
        "current": current,
        "gap": gap,
        "state": state,
        "blocking_open": blocking,
        "warning": _strict_target_warning(warning, state, blocking),
    }


def _count_issue_for_detector(by_detector: dict[str, int], issue: dict) -> None:
    detector = issue.get("detector", "unknown")
    if detector in STRUCTURAL_MERGE:
        detector = "structural"
    by_detector[detector] = by_detector.get(detector, 0) + 1
    if is_review_defect_work_item(issue) and coerce_mapping(issue.get("detail")).get("holistic"):
        by_detector["review_holistic"] = by_detector.get("review_holistic", 0) + 1
    if is_assessment_request(issue):
        by_detector["assessment_request"] = by_detector.get("assessment_request", 0) + 1


def count_open_by_detector(issues: dict) -> dict[str, int]:
    """Count open issues by detector, merging structural sub-detectors."""
    by_detector: dict[str, int] = {}
    for issue in issues.values():
        if issue["status"] != "open" or issue.get("suppressed"):
            continue
        _count_issue_for_detector(by_detector, issue)
    if by_detector.get("review", 0) > 0:
        by_detector["review_uninvestigated"] = _count_uninvestigated_review(issues)
    return by_detector


def count_blocking_open(issues: Mapping[str, Issue]) -> int:
    """Count the shared open blocker inventory returned by blocker IDs."""
    return len(blocking_open_ids(issues))


def count_open_dimensions(issues: dict) -> int:
    """Count distinct dimensions represented by open, unsuppressed issues.

    Review work items and concerns name their dimension in ``detail``; every
    other issue inherits it from its detector's scoring policy. Unmapped and
    synthetic items contribute nothing, so the count cannot exceed the
    dimensions the scoped inventory actually names.
    """
    dimensions: set[str] = set()
    for issue in issues.values():
        if issue["status"] != "open" or issue.get("suppressed"):
            continue
        dimension = _dimension_for_issue(issue)
        if dimension:
            dimensions.add(dimension)
    return len(dimensions)


def resolve_badge_path(project_root: Path) -> tuple[str, Path]:
    """Resolve badge path from config, defaulting to root-level scorecard.png."""
    default_rel = "scorecard.png"
    config = {}
    try:
        config = _load_config()
    except (AttributeError, OSError):
        config = {}

    raw_path = default_rel
    if isinstance(config, dict):
        config.setdefault("badge_path", default_rel)
        configured = config.get("badge_path")
        if isinstance(configured, str) and configured.strip():
            raw_path = configured.strip()

    path = Path(raw_path)
    is_root_anchored = bool(path.root)
    if not path.is_absolute() and not is_root_anchored:
        return raw_path, project_root / path

    try:
        rel_path = str(path.relative_to(project_root))
    except ValueError:
        rel_path = str(path)
    return rel_path, path


def compute_badge_status() -> BadgeStatus:
    """Check configured scorecard path and whether README references it."""
    project_root = get_project_root()
    scorecard_rel, scorecard_path = resolve_badge_path(project_root)
    generated = scorecard_path.exists()
    in_readme = generated and _readme_mentions_scorecard(project_root, scorecard_rel)
    return {
        "generated": generated,
        "in_readme": in_readme,
        "path": scorecard_rel,
        "recommendation": _badge_recommendation(
            generated, in_readme, scorecard_rel
        ),
    }


def compute_primary_action(actions: list[ActionItem]) -> PrimaryAction | None:
    """Pick the highest-priority action for user-facing guidance."""
    if not actions:
        return None
    top = actions[0]
    command = str(top.get("command", "")).strip()
    if not command:
        return None
    description = str(top.get("description", "")).strip() or "run highest-impact action"
    return {
        "command": command,
        "description": description,
    }


def compute_why_now(
    phase: str,
    strategy: StrategyResult,
    primary_action: PrimaryAction | None,
) -> str:
    """Explain why the recommended action should happen now."""
    hint = str(strategy.get("hint", "")).strip()
    if hint:
        return hint
    if primary_action and primary_action.get("description"):
        return str(primary_action["description"])
    phase_default = {
        "first_scan": "Start with highest-impact issues to establish a clean baseline.",
        "regression": "Recent regressions should be contained before new work.",
        "stagnation": "Current approach is stalling; tackle a different high-impact lane.",
        "maintenance": "Keep the codebase stable by resolving new risk quickly.",
    }
    return phase_default.get(phase, "Address the highest-impact open issues first.")


def compute_verification_step(_command: str | None) -> VerificationStep:
    """Verification step returned with every narrative plan."""
    return {
        "command": "amussis scan",
        "reason": "revalidate after changes",
    }


def compute_risk_flags(state: StateModel, debt: DebtAnalysis) -> list[RiskFlag]:
    """Build ordered risk flags from suppression and wontfix debt signals."""
    flags = [
        flag
        for flag in (
            _ignore_suppression_flag(state, _HIGH_IGNORE_SUPPRESSION_THRESHOLD),
            _wontfix_gap_flag(debt, _WONTFIX_GAP_THRESHOLD),
        )
        if flag is not None
    ]
    flags.sort(key=lambda flag: _RISK_SEVERITY_ORDER.get(flag.get("severity"), 99))
    return flags


def compute_score_temporality(
    state: StateModel,
    issues: dict,
    plan: Mapping[str, Any] | None,
) -> ScoreTemporality:
    """State what the on-record estimate covers and what awaits verification.

    Every resolve recomputes the persisted aggregates from the current
    inventory (``recompute_stats``), so the live estimate already
    reflects resolutions recorded after the last scan — claiming the
    number is frozen at scan time would be false. What a rescan alone
    verifies is narrower: that fixed items stay absent, denominators
    and coverage are re-measured, and nothing reopened unnoticed. This
    block says exactly that: ``measured_at`` is the last completed scan
    (``last_scan_for_lang``/``scan_count_total`` over the per-language
    ``scan_metadata`` entries), ``resolved_since_scan`` counts, by
    issue id, the *fixed* resolutions recorded after it (manual
    resolves stamp ``resolved_at`` on a ``fixed``/``auto_resolved``
    record; plan execution-log entries count only under the canonical
    fixed-resolve rule — action ``resolve`` with no explicit non-fixed
    ``detail.status``), and ``rescan_recommended`` flags that the
    post-scan fixes still await scan verification. Dispositions that
    are not fixes (wontfix, false positive) never count as progress
    awaiting verification.

    Without a parseable last scan (``last_scan_for_lang``) there is no scan
    boundary to count since, so the block stays measured-at-nothing: zero
    counted, no recommendation, no message — never an inverted claim that
    every historical resolution is "since scan".
    """
    measured_at = coerce_text(last_scan_for_lang(state) or None) or None
    measured_dt = parse_review_timestamp(measured_at)
    scan_count = scan_count_total(state) if measured_at else None
    resolved_ids = (
        _resolved_ids_since(issues, plan, measured_dt)
        if measured_dt is not None
        else set()
    )
    resolved_since = len(resolved_ids)
    bound_measured_at = measured_at if measured_dt is not None else None
    return {
        "measured_at": bound_measured_at,
        "scan_count": scan_count if measured_dt is not None else None,
        "resolved_since_scan": resolved_since,
        "rescan_recommended": resolved_since > 0,
        "message": _temporality_message(bound_measured_at, resolved_since),
    }


def history_for_lang(raw_history: list[dict], lang: str | None) -> list[dict]:
    if not lang:
        return raw_history
    return [entry for entry in raw_history if entry.get("lang") in (lang, None)]


def scoped_issues(state: StateModel) -> dict[str, Issue]:
    """The inventory in scan scope, skipping non-record entries.

    A corrupt inventory can hold values that are not work-item mappings;
    they carry no path to scope and must read as absent, not crash the
    caller that only wanted the scoped records.
    """
    inventory = work_items_of(state) or coerce_mapping(state.get("issues"))
    records: dict[str, Issue] = {
        str(issue_id): cast(Issue, issue)
        for issue_id, issue in inventory.items()
        if isinstance(issue, Mapping)
    }
    return path_scoped_issues(records, scan_path_of(state))


__all__ = [
    "compute_badge_status",
    "compute_primary_action",
    "compute_risk_flags",
    "compute_score_temporality",
    "compute_strict_target",
    "compute_verification_step",
    "compute_why_now",
    "blocking_open_ids",
    "count_blocking_open",
    "count_open_by_detector",
    "count_open_dimensions",
    "history_for_lang",
    "resolve_target_strict_score",
    "score_snapshot",
    "scoped_issues",
]
