"""Shared issue-dict builders for scoring tests."""

from __future__ import annotations


def make_issue(
    detector: str,
    *,
    status: str = "open",
    confidence: str = "high",
    file: str = "a.py",
    zone: str = "production",
    detail: dict | None = None,
    empty_detail: bool = False,
) -> dict:
    """Build one finding dict, omitting ``detail`` unless supplied or requested."""
    issue = {
        "detector": detector,
        "status": status,
        "confidence": confidence,
        "file": file,
        "zone": zone,
    }
    if detail is not None:
        issue["detail"] = detail
    elif empty_detail:
        issue["detail"] = {}
    return issue


def make_issue_with_empty_detail(detector: str, **kwargs: object) -> dict:
    """Build one finding dict that always carries a ``detail`` mapping."""
    return make_issue(detector, empty_detail=True, **kwargs)


def issues_dict(*issues: dict) -> dict:
    """Index issues by their string position."""
    return {str(index): issue for index, issue in enumerate(issues)}
