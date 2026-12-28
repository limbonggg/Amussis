"""Shared concern issue builders for detector tests."""

from __future__ import annotations


def make_issue(
    detector: str,
    file: str,
    name: str,
    *,
    detail: dict | None = None,
    status: str = "open",
) -> dict:
    fid = f"{detector}::{file}::{name}"
    return {
        "id": fid,
        "detector": detector,
        "file": file,
        "tier": 3,
        "confidence": "high",
        "summary": f"test issue {name}",
        "detail": detail or {},
        "status": status,
        "note": None,
        "first_seen": "2026-01-01T00:00:00+00:00",
        "last_seen": "2026-01-01T00:00:00+00:00",
        "resolved_at": None,
        "reopen_count": 0,
    }


def state_with_issues(*issues: dict) -> dict:
    return {"issues": {f["id"]: f for f in issues}}
