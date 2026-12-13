"""Scan-scope helpers shared by state filtering and scoring integration."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from amussis.base.enums import Status
from amussis.engine.contracts.issues import is_defect_work_item
from amussis.engine.contracts.state_reads import (
    scan_metadata_by_lang,
    scan_path_of as _contracts_scan_path_of,
)
from amussis.engine.contracts.issues import Issue


def path_scoped_issues(
    issues: dict[str, Issue],
    scan_path: str | None,
) -> dict[str, Issue]:
    """Filter issues to those within the given scan path."""
    return {
        issue_id: issue
        for issue_id, issue in issues.items()
        if issue_in_scan_scope(str(issue.get("file", "")), scan_path)
    }


def issue_in_scan_scope(file_path: str, scan_path: str | None) -> bool:
    """Return True when a file path belongs to the active scan scope.

    ``scan_path`` is persisted input, so it can be any JSON value, and this
    function calls ``str`` methods on it.  A non-string scope is read as "all
    findings" — the same contract :func:`scan_path_of` documents — instead of
    raising out of ``status``/``next`` render, which pass the persisted value
    straight through.
    """
    if not isinstance(scan_path, str) or not scan_path or scan_path == ".":
        return True
    prefix = scan_path.rstrip("/") + "/"
    return (
        file_path.startswith(prefix)
        or file_path == scan_path
        or file_path == "."
    )


def scan_path_of(state: Mapping[str, Any], lang: str | None = None) -> str | None:
    """Read a persisted scan scope as a string (contracts.state_reads).

    The scope is persisted input, so it can be any JSON value, and scope
    filtering calls ``str`` methods on it. A corrupt scope is read as "all
    findings" instead of raising out of a status render. The derivation
    lives in :func:`contracts.state_reads.scan_path_of` — this wrapper is
    the in-package reader for scope filtering.
    """
    return _contracts_scan_path_of(state, lang)


def objective_backlog_count(
    issues: dict[str, Issue],
    scan_path: str | None,
    *,
    skipped_ids: frozenset[str] | set[str] = frozenset(),
) -> int:
    """Open, in-scope defect work that still needs action.

    This counts the same population as :func:`open_scope_breakdown`'s
    ``in_scope`` -- open, not suppressed, inside the scan scope -- restricted to
    defect work items and excluding ids the user has attested out through the
    plan's ``skipped`` map.

    Confidence and zone downgrades deliberately do NOT remove an item here.  A
    low-confidence finding in a test file is still open, still in scope, and
    still printed by ``open (in-scope)``; a banner claiming the objective queue
    is complete must not ignore it.  (The work-queue snapshot applies those
    filters, which is why ``snapshot.objective_in_scope_count`` cannot answer
    this question.)
    """
    count = 0
    for issue_id, issue in issues.items():
        if issue.get("suppressed"):
            continue
        if issue.get("status") != Status.OPEN:
            continue
        if issue_id in skipped_ids:
            continue
        if not is_defect_work_item(issue):
            continue
        if issue_in_scan_scope(str(issue.get("file", "")), scan_path):
            count += 1
    return count


def open_scope_breakdown(
    issues: dict[str, Issue],
    scan_path: str | None,
    *,
    detector: str | None = None,
) -> dict[str, int]:
    """Return open-issue counts split by in-scope vs out-of-scope carryover."""
    in_scope = 0
    out_of_scope = 0

    for issue in issues.values():
        if issue.get("suppressed"):
            continue
        if issue.get("status") != Status.OPEN:
            continue
        if detector is not None and issue.get("detector") != detector:
            continue
        file_path = str(issue.get("file", ""))
        if issue_in_scan_scope(file_path, scan_path):
            in_scope += 1
        else:
            out_of_scope += 1

    return {
        "in_scope": in_scope,
        "out_of_scope": out_of_scope,
        "global": in_scope + out_of_scope,
    }


__all__ = [
    "issue_in_scan_scope",
    "objective_backlog_count",
    "open_scope_breakdown",
    "path_scoped_issues",
    "scan_path_of",
]
