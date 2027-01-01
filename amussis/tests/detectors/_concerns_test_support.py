"""Shared concern issue builders for detector tests."""

from __future__ import annotations

from amussis.engine.contracts.issues import make_issue as _production_make_issue


def make_issue(
    detector: str,
    file: str,
    name: str,
    *,
    detail: dict | None = None,
    status: str = "open",
) -> dict:
    issue = _production_make_issue(
        detector,
        file,
        name,
        tier=3,
        confidence="high",
        summary=f"test issue {name}",
        detail=dict(detail) if detail else {},
    )
    issue["status"] = status
    return issue


def state_with_issues(*issues: dict) -> dict:
    return {"issues": {f["id"]: f for f in issues}}
