"""Shared state and cluster builders for epic triage tests."""

from __future__ import annotations


def review_issues(
    *ids: str, dimension: str = "abstraction_fitness"
) -> dict[str, dict]:
    """Build open review issue entries keyed by issue ID."""
    return {
        fid: {
            "status": "open",
            "detector": "review",
            "file": "test.py",
            "summary": f"Review issue {fid}",
            "confidence": "medium",
            "tier": 2,
            "detail": {"dimension": dimension},
        }
        for fid in ids
    }


def review_state(*ids: str) -> dict:
    """Build minimal state with open review issues."""
    work_items = review_issues(*ids)
    return {
        "work_items": work_items,
        "issues": work_items,
        "scan_count": 5,
        "dimension_scores": {},
    }


def empty_state() -> dict:
    work_items: dict[str, dict] = {}
    return {
        "work_items": work_items,
        "issues": work_items,
        "scan_count": 1,
        "dimension_scores": {},
    }


def epic_cluster(
    name: str,
    *,
    thesis: str = "x",
    issue_ids: list[str] | None = None,
    dismissed: list[str] | None = None,
    status: str | None = None,
    **extra: object,
) -> dict:
    cluster: dict[str, object] = {
        "name": name,
        "thesis": thesis,
        "direction": "delete",
        "issue_ids": list(issue_ids or []),
    }
    if dismissed is not None:
        cluster["dismissed"] = dismissed
    if status is not None:
        cluster["status"] = status
    cluster["auto"] = True
    cluster["cluster_key"] = f"epic::{name}"
    cluster.update(extra)
    return cluster
