"""Shared issue and queue builders for the work-queue test modules."""

from __future__ import annotations

from amussis.engine._work_queue.core import QueueBuildOptions
from amussis.engine._work_queue.core import build_work_queue as _build_work_queue
from amussis.tests._state_fixtures import issue_record


def build_work_queue(state, **kwargs):
    return _build_work_queue(state, options=QueueBuildOptions(**kwargs))


def make_issue(
    fid: str,
    *,
    detector: str = "smells",
    file: str = "src/a.py",
    tier: int = 3,
    confidence: str = "medium",
    status: str = "open",
    detail: dict | None = None,
) -> dict:
    return issue_record(
        fid,
        detector=detector,
        file=file,
        tier=tier,
        confidence=confidence,
        summary=fid,
        status=status,
        detail=detail,
    )


def subjective_dimension(
    dimension_key: str,
    *,
    score: float,
    failing: int = 0,
    checks: int | None = None,
    tier: int | None = None,
    placeholder: bool | None = None,
    stale: bool = False,
) -> dict:
    detector: dict[str, object] = {"dimension_key": dimension_key}
    if placeholder is not None:
        detector["placeholder"] = placeholder
    entry: dict[str, object] = {
        "score": score,
        "strict": score,
        "failing": failing,
        "detectors": {"subjective_assessment": detector},
    }
    if checks is not None:
        entry["checks"] = checks
    if tier is not None:
        entry["tier"] = tier
    if stale:
        entry["stale"] = True
    return entry


def plan_refresh_state(
    *,
    scan_count: int = 1,
    lifecycle_phase: str | None = None,
    subjective_review_completed_at_scan_count: int | None = None,
) -> dict:
    refresh: dict[str, object] = {}
    if lifecycle_phase is not None:
        refresh["lifecycle_phase"] = lifecycle_phase
    refresh["postflight_scan_completed_at_scan_count"] = scan_count
    if subjective_review_completed_at_scan_count is not None:
        refresh["subjective_review_completed_at_scan_count"] = (
            subjective_review_completed_at_scan_count
        )
    return refresh


def stale_naming_fixture(
    *, objective_backlog: bool = True
) -> tuple[list[dict], dict, dict]:
    issues = (
        [
            make_issue(f"smells::src/{c}.py::x", detector="smells", tier=3)
            for c in "abcd"
        ]
        if objective_backlog
        else []
    )
    dimension_scores = {
        "Naming quality": subjective_dimension(
            "naming_quality", score=70.0, failing=1
        ),
    }
    assessments = {
        "naming_quality": {
            "score": 70.0,
            "needs_review_refresh": True,
            "stale_since": "2026-01-01T00:00:00+00:00",
        }
    }
    return issues, dimension_scores, assessments
