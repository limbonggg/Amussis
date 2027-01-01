"""Shared state fixtures for plan, persistence and queue tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from amussis.engine._state.schema import empty_state
from amussis.engine.contracts.issues import ensure_work_item_semantics

UNUSED_ITEM_ID = "unused::pkg/a.py::foo"
SCAN_TIMESTAMP = "2026-01-01T00:00:00+00:00"


def unused_work_item(item_id: str = UNUSED_ITEM_ID) -> dict:
    """Build the open unused-import work item shared by plan persistence tests."""
    item = {
        "id": item_id,
        "detector": "unused",
        "tier": 1,
        "status": "open",
        "file": "pkg/a.py",
        "confidence": "high",
        "summary": "unused import",
    }
    ensure_work_item_semantics(item)
    return item


def review_work_item(issue_id: str, *, file: str, summary: str) -> dict:
    """Build an open design-coherence review work item."""
    item = {
        "id": issue_id,
        "status": "open",
        "detector": "review",
        "file": file,
        "summary": summary,
        "confidence": "high",
        "tier": 3,
        "detail": {"dimension": "design_coherence"},
    }
    ensure_work_item_semantics(item)
    return item


def state_with_review_item(issue_id: str, *, file: str, summary: str) -> dict:
    """Build a scanned state carrying one review work item."""
    state = empty_state()
    state["last_scan"] = SCAN_TIMESTAMP
    state["work_items"][issue_id] = review_work_item(
        issue_id, file=file, summary=summary
    )
    return state


def prepare_state_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch | None = None,
    *,
    explicit_backend: bool = False,
) -> Path:
    """Create the ``tmp_path/.amussis`` parent directory and return its state path."""
    state_path = tmp_path / ".amussis" / "state.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    if explicit_backend:
        if monkeypatch is None:
            raise ValueError("explicit_backend requires monkeypatch")
        monkeypatch.setenv("AMUSSIS_STATE_BACKEND", "sqlite")
    return state_path


def assert_fresh_start_plan_load(status: Any) -> dict:
    """Assert *status* degraded to a fresh plan through a ValueError."""
    assert status.degraded is True
    assert status.error_kind == "ValueError"
    assert status.recovery == "fresh_start"
    assert status.plan is not None
    assert status.plan["queue_order"] == []
    return status.plan


def issue_record(
    fid: str,
    *,
    detector: str,
    file: str,
    tier: int,
    confidence: str,
    summary: str,
    status: str,
    detail: dict | None = None,
) -> dict:
    """Build the minimal issue mapping shared by plan and work-queue tests."""
    issue = {
        "id": fid,
        "detector": detector,
        "file": file,
        "tier": tier,
        "confidence": confidence,
        "summary": summary,
        "status": status,
        "detail": dict(detail) if detail else {},
    }
    ensure_work_item_semantics(issue)
    return issue


def dimension_score(dim_key: str, *, score: float, placeholder: bool) -> dict:
    """Build one subjective dimension score record."""
    return {
        "score": score,
        "strict": score,
        "checks": 1,
        "failing": 0,
        "detectors": {
            "subjective_assessment": {
                "dimension_key": dim_key,
                "placeholder": placeholder,
            }
        },
    }


def stale_dimension_records(
    dim_keys: tuple[str, ...],
    *,
    score: float,
    refresh_reason: str | None = None,
) -> tuple[dict, dict]:
    """Build stale dimension scores and assessments for *dim_keys*."""
    dim_scores: dict = {}
    assessments: dict = {}
    for dim_key in dim_keys:
        dim_scores[dim_key] = dimension_score(
            dim_key, score=score, placeholder=False
        )
        assessment: dict = {
            "score": score,
            "needs_review_refresh": True,
        }
        if refresh_reason is not None:
            assessment["refresh_reason"] = refresh_reason
        assessment["stale_since"] = "2025-01-01T00:00:00+00:00"
        assessments[dim_key] = assessment
    return dim_scores, assessments


def stale_subjective_state(
    *dim_keys: str,
    score: float = 50.0,
    scan_history: list[dict] | None = None,
) -> dict:
    """Build a state whose subjective dimensions are stale (previously scored).

    Both inventory keys alias one empty dict.
    """
    dim_scores, assessments = stale_dimension_records(
        dim_keys,
        score=score,
        refresh_reason="mechanical_issues_changed",
    )
    shared_items: dict = {}
    state: dict = {
        "work_items": shared_items,
        "issues": shared_items,
        "scan_count": 5,
    }
    state["dimension_scores"] = dim_scores
    state["subjective_assessments"] = assessments
    if scan_history is not None:
        state["scan_history"] = scan_history
    return state


def unscored_subjective_state(*dim_keys: str) -> dict:
    """Build a state with unscored (placeholder) subjective dimensions."""
    dim_scores: dict = {}
    assessments: dict = {}
    for dim_key in dim_keys:
        dim_scores[dim_key] = dimension_score(
            dim_key, score=0, placeholder=True
        )
        assessments[dim_key] = {
            "score": 0.0,
            "source": "scan_reset_subjective",
            "placeholder": True,
        }
    shared_items: dict = {}
    state: dict = {
        "work_items": shared_items,
        "issues": shared_items,
    }
    state["scan_count"] = 1
    state["dimension_scores"] = dim_scores
    state["subjective_assessments"] = assessments
    return state
