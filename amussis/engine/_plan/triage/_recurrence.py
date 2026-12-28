"""Shared dimension grouping for triage recurrence summaries."""

from __future__ import annotations

from amussis.base.coercions import coerce_mapping


def issue_dimension(issue: dict) -> str:
    """Return the issue's dimension name, or an empty string when absent."""
    detail = coerce_mapping(issue.get("detail"))
    dimension = detail.get("dimension", "")
    return dimension if isinstance(dimension, str) else ""


def issues_by_dimension(issues: dict[str, dict]) -> dict[str, list[str]]:
    """Group issue IDs by dimension while preserving input order."""
    grouped: dict[str, list[str]] = {}
    for issue_id, issue in issues.items():
        dimension = issue_dimension(issue)
        if dimension:
            grouped.setdefault(dimension, []).append(issue_id)
    return grouped
