"""Resolution helpers for review re-import workflows."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from amussis.base.coercions import coerce_mapping
from amussis.base.enums import Status
from amussis.engine.contracts.issues import (
    Issue,
    utc_now,
)
from amussis.engine.contracts.state_reads import work_items_of
from amussis.engine.contracts.state_types import StateModel

if TYPE_CHECKING:
    from amussis.state_io import ScanDiff


def _should_dispose_issue(
    issue: Issue,
    disposition: str,
    should_resolve: Callable[[Issue], bool],
) -> bool:
    status = issue.get("status")
    # A quarantined row is still disposable — a later
    # --resolve-missing (or full-sweep+coverage) confirmation pass
    # transitions it quarantined -> fixed. The quarantine pass
    # itself only ever selects open rows (its rows are already held).
    if disposition == "quarantined":
        if status != "open":
            return False
    elif status not in ("open", Status.QUARANTINED):
        return False
    return should_resolve(issue)


def _quarantine_issue(
    issue_id: str,
    issue: Issue,
    *,
    diff: ScanDiff,
    note: str,
) -> None:
    issue["status"] = Status.QUARANTINED
    issue["resolved_at"] = None
    issue["note"] = note
    issue.pop("resolution_attestation", None)
    issue.pop("resolution_kind", None)
    detail = coerce_mapping(issue.get("detail"))
    entry = {
        "id": str(issue_id),
        "dimension": str(detail.get("dimension", "")),
        "identifier": str(issue_id).rsplit("::", 1)[-1],
    }
    details = diff.setdefault("quarantined_details", [])
    if isinstance(details, list):
        details.append(entry)
    by_dimension = diff.setdefault("quarantine_by_dimension", {})
    if isinstance(by_dimension, dict) and entry["dimension"]:
        bucket = by_dimension.setdefault(entry["dimension"], [])
        if isinstance(bucket, list):
            bucket.append(entry["id"])
    diff["quarantined"] = int(diff.get("quarantined", 0) or 0) + 1


def _mark_issue_fixed(
    issue_id: str,
    issue: Issue,
    *,
    diff: ScanDiff,
    note: str,
    now: str,
) -> None:
    issue["status"] = Status.FIXED
    issue["resolved_at"] = now
    issue["note"] = note
    issue["resolution_attestation"] = {
        "kind": "agent_import",
        "text": note,
        "attested_at": now,
        "scan_verified": False,
    }
    diff["auto_resolved"] += 1
    resolved_details = diff.get("resolved_details")
    if isinstance(resolved_details, list):
        detail = coerce_mapping(issue.get("detail"))
        resolved_details.append(
            {
                "id": str(issue_id),
                "dimension": str(detail.get("dimension", "")),
                "identifier": str(issue_id).rsplit("::", 1)[-1],
            }
        )


def auto_resolve_review_issues(
    state: StateModel,
    *,
    new_ids: set[str],
    diff: ScanDiff,
    note: str,
    should_resolve: Callable[[Issue], bool],
    utc_now_fn=utc_now,
    disposition: str = "fixed",
) -> None:
    """Dispose of stale open review issues an import superseded.

    ``disposition="fixed"`` (the default for every caller but the holistic
    stale pass) stamps the issue fixed with an unverified agent-import
    attestation and counts it in ``diff["auto_resolved"]``.

    ``disposition="quarantined"`` instead moves the issue to
    the ``quarantined`` status: no ``resolved_at``, no resolution
    attestation, no score credit. The issue is held for the operator
    (reopen, or confirm via ``--resolve-missing``) instead of being declared
    fixed on the strength of an omission. Quarantined ids are reported per
    dimension in ``diff["quarantined_details"]`` /
    ``diff["quarantine_by_dimension"]`` and counted in
    ``diff["quarantined"]`` — never in ``auto_resolved``.
    """
    work_items = work_items_of(state) or coerce_mapping(state.get("issues"))
    state["work_items"] = work_items
    state["issues"] = work_items
    diff.setdefault("auto_resolved", 0)
    if disposition == "fixed":
        diff.setdefault("resolved_details", [])
    for issue_id, issue in work_items.items():
        if issue_id in new_ids:
            continue
        if not _should_dispose_issue(issue, disposition, should_resolve):
            continue
        now = utc_now_fn()
        if disposition == "quarantined":
            _quarantine_issue(issue_id, issue, diff=diff, note=note)
            continue
        _mark_issue_fixed(issue_id, issue, diff=diff, note=note, now=now)
