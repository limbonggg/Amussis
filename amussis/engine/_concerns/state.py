"""State readers for concern generation."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from amussis.base.coercions import coerce_mapping
from amussis.base.enums import Status
from amussis.engine.contracts.issues import suppressed_issue_ids
from amussis.engine.contracts.state_reads import work_items_of
from amussis.engine.contracts.state_types import StateModel


def _open_issues(state: StateModel) -> list[dict[str, Any]]:
    """Return all open issues from state, suppressed rows included.

    Suppressed rows stay ``open`` in state (suppression is reversible:
    a later scan corroboration clears it), so callers judging whether an
    issue *exists* -- dismissal cleanup -- must see them.
    """
    issues = (work_items_of(state) or coerce_mapping(state.get("issues")))
    return [
        finding for finding in issues.values()
        if isinstance(finding, dict) and finding.get("status") == Status.OPEN
    ]


def _actionable_open_issues(state: StateModel) -> list[dict[str, Any]]:
    """Return open issues that can still produce work, suppressed excluded.

    Suppressed rows are silenced: aggregating them into concerns would
    feed review batches for findings the operator already dismissed.
    """
    issues = (work_items_of(state) or coerce_mapping(state.get("issues")))
    suppressed = suppressed_issue_ids(issues)
    return [
        finding
        for issue_id, finding in issues.items()
        if issue_id not in suppressed
        and isinstance(finding, dict)
        and finding.get("status") == Status.OPEN
    ]


def _group_by_file(state: StateModel) -> dict[str, list[dict[str, Any]]]:
    """Group actionable open issues by file, excluding holistic (file='.') issues."""
    by_file: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for finding in _actionable_open_issues(state):
        file = finding.get("file", "")
        if file and file != ".":
            by_file[file].append(finding)
    return dict(by_file)


__all__ = ["_actionable_open_issues", "_group_by_file", "_open_issues"]
