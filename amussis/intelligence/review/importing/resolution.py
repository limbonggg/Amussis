"""Resolution helpers for review re-import workflows."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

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

    ``disposition="quarantined"`` (RV-P0-3/D-E) instead moves the issue to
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
        # RV-P0-3: a quarantined row is still disposable — a later
        # --resolve-missing (or full-sweep+coverage) confirmation pass
        # transitions it quarantined -> fixed. The quarantine pass
        # itself only ever selects open rows (its rows are already held).
        if disposition == "quarantined":
            if issue.get("status") != "open":
                continue
        elif issue.get("status") not in ("open", Status.QUARANTINED):
            continue
        if not should_resolve(issue):
            continue
        now = utc_now_fn()
        if disposition == "quarantined":
            issue["status"] = Status.QUARANTINED
            issue["resolved_at"] = None
            issue["note"] = note
            issue.pop("resolution_attestation", None)
            issue.pop("resolution_kind", None)
            detail = issue.get("detail") if isinstance(issue.get("detail"), dict) else {}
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
            continue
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
            detail = issue.get("detail") if isinstance(issue.get("detail"), dict) else {}
            resolved_details.append(
                {
                    "id": str(issue_id),
                    "dimension": str(detail.get("dimension", "")),
                    "identifier": str(issue_id).rsplit("::", 1)[-1],
                }
            )
