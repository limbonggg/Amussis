"""Leaf helpers for narrative signal computation."""

from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from amussis.base.coercions import coerce_mapping
from amussis.base.output.pluralize import pluralize
from amussis.engine.contracts.issues import (
    SYNTHETIC_TASK_ORIGIN,
    is_assessment_request,
    is_review_defect_work_item,
    is_review_work_item,
    normalized_work_item_origin,
)
from amussis.engine.contracts.review_dimensions.keys import normalize_dimension_name
from amussis.engine.contracts.state_types import StateModel
from amussis.engine.state_api import detector_policy
from amussis.intelligence.narrative.review_staleness import parse_review_timestamp
from amussis.intelligence.narrative.types import DebtAnalysis, RiskFlag


def _issue_resolved_after(issue: Mapping[str, Any], measured_dt: datetime) -> bool:
    """True when *issue* records a fix stamped after the measured scan."""
    if issue.get("status") not in ("fixed", "auto_resolved"):
        return False
    resolved_dt = parse_review_timestamp(issue.get("resolved_at"))
    return resolved_dt is not None and resolved_dt > measured_dt


def _plan_entry_is_fix(entry: Mapping[str, Any]) -> bool:
    """True when a plan execution-log entry records a fixed resolve."""
    if entry.get("action") != "resolve":
        return False
    detail = entry.get("detail")
    if isinstance(detail, Mapping) and detail.get("status") not in (None, "fixed"):
        return False
    return True


def _plan_entry_ids_after(entry: Mapping[str, Any], measured_dt: datetime) -> list[str]:
    """Issue ids from one plan entry resolved after the measured scan."""
    stamp_dt = parse_review_timestamp(entry.get("timestamp"))
    if stamp_dt is None or stamp_dt <= measured_dt:
        return []
    return [
        issue_id
        for issue_id in entry.get("issue_ids") or []
        if isinstance(issue_id, str) and issue_id
    ]


def _plan_resolved_ids_after(plan: Mapping[str, Any], measured_dt: datetime) -> set[str]:
    """Issue ids fixed by plan execution-log entries after the measured scan."""
    resolved_ids: set[str] = set()
    for entry in plan.get("execution_log") or []:
        if not isinstance(entry, Mapping) or not _plan_entry_is_fix(entry):
            continue
        resolved_ids.update(_plan_entry_ids_after(entry, measured_dt))
    return resolved_ids


def _resolved_ids_since(
    issues: Mapping[str, Any],
    plan: Mapping[str, Any] | None,
    measured_dt: datetime,
) -> set[str]:
    """Issue ids with fixed resolutions recorded after the measured scan."""
    resolved_ids: set[str] = set()
    for issue_id, issue in issues.items():
        if isinstance(issue, Mapping) and _issue_resolved_after(issue, measured_dt):
            resolved_ids.add(str(issue_id))
    if isinstance(plan, Mapping):
        resolved_ids.update(_plan_resolved_ids_after(plan, measured_dt))
    return resolved_ids


def _temporality_message(measured_at: str | None, resolved_since: int) -> str | None:
    """Build the score-temporality sentence for one scan boundary."""
    if measured_at is None:
        return None
    if resolved_since:
        fix_word = "fix" if resolved_since == 1 else "fixes"
        return (
            f"Live estimate reflects {resolved_since} {fix_word} "
            f"recorded since the scan at {measured_at}; "
            "rescan recommended to verify they stay fixed."
        )
    return (
        f"Live estimate reflects the scan at {measured_at}; "
        "rescan verifies coverage and denominators."
    )


def _readme_mentions_scorecard(project_root: Path, scorecard_rel: str) -> bool:
    """True when the project's README references the scorecard path."""
    for readme_name in ("README.md", "readme.md", "README.MD"):
        readme_path = project_root / readme_name
        if not readme_path.exists():
            continue
        try:
            return scorecard_rel in readme_path.read_text(
                encoding="utf-8", errors="replace"
            )
        except OSError:
            return False
    return False


def _badge_recommendation(
    generated: bool, in_readme: bool, scorecard_rel: str
) -> str | None:
    """Recommend adding the generated badge to README when absent."""
    if generated and not in_readme:
        return f'Add to README: <img src="{scorecard_rel}" width="100%">'
    return None


def _count_uninvestigated_review(issues: Mapping[str, Any]) -> int:
    """Count open review defects without a recorded investigation."""
    return sum(
        1
        for issue in issues.values()
        if issue.get("status") == "open"
        and not issue.get("suppressed")
        and is_review_defect_work_item(issue)
        and not coerce_mapping(issue.get("detail")).get("investigation")
    )


def _dimension_for_issue(issue: Mapping[str, Any]) -> str | None:
    """Resolve one issue's normalized dimension, or None when unmapped."""
    if is_assessment_request(issue) or (
        normalized_work_item_origin(issue) == SYNTHETIC_TASK_ORIGIN
    ):
        return None
    if is_review_work_item(issue):
        raw_dimension = coerce_mapping(issue.get("detail")).get("dimension")
    else:
        raw_dimension = detector_policy(
            str(issue.get("detector") or "unknown")
        ).dimension
    if not isinstance(raw_dimension, str):
        return None
    return normalize_dimension_name(raw_dimension) or None


def _ignore_suppression_flag(
    state: StateModel, threshold: float
) -> RiskFlag | None:
    """Build the high-ignore-suppression flag when thresholds are crossed."""
    ignore_integrity = coerce_mapping(state.get("ignore_integrity"))
    suppressed_pct = float(ignore_integrity.get("suppressed_pct", 0.0) or 0.0)
    ignored_count = int(ignore_integrity.get("ignored", 0) or 0)
    if not (suppressed_pct >= threshold or ignored_count >= 100):
        return None
    severity = "high" if suppressed_pct >= 40.0 or ignored_count >= 200 else "medium"
    message = (
        f"{suppressed_pct:.1f}% issues hidden by ignore patterns"
        if suppressed_pct > 0
        else f"{ignored_count} issues hidden by ignore patterns"
    )
    return {
        "type": "high_ignore_suppression",
        "severity": severity,
        "message": message,
    }


def _wontfix_gap_flag(debt: DebtAnalysis, threshold: float) -> RiskFlag | None:
    """Build the wontfix-gap flag when gap or count thresholds are crossed."""
    wontfix_count = int(debt.get("wontfix_count", 0) or 0)
    overall_gap = float(debt.get("overall_gap", 0.0) or 0.0)
    if not (overall_gap >= threshold or wontfix_count > 0):
        return None
    severity = "high" if overall_gap >= 5.0 or wontfix_count >= 50 else "medium"
    return {
        "type": "wontfix_gap",
        "severity": severity,
        "message": (
            f"Strict/lenient gap is {overall_gap:.1f} pts with "
            f"{pluralize(wontfix_count, 'wontfix issue')}"
        ),
    }
