"""Resolution helpers for review re-import workflows."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, cast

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
    attestation_kind: str = "agent_import",
    attestation_text: str | None = None,
    outcome_key: str = "auto_resolved",
    via: str | None = None,
) -> None:
    """Dispose of stale open review issues an import superseded.

    ``disposition="fixed"`` (the default for automatic stale passes) stamps
    the issue fixed with an unverified ``agent_import`` attestation
    (``scan_verified: false``) and counts it in ``diff["auto_resolved"]``.
    Callers with a distinct unverified provenance override
    ``attestation_kind`` / ``attestation_text`` / ``outcome_key`` / ``via``:
    operator-confirmed ``--resolve-missing`` resolutions record
    ``kind="operator_resolve_missing"`` with the operator's attestation text
    and count in ``diff["operator_resolved"]``, never ``agent_import`` or
    ``auto_resolved``. Fixed rows land in ``diff["resolved_details"]`` with
    their ``via`` label.

    ``disposition="quarantined"`` instead moves the issue to
    the ``quarantined`` status: no ``resolved_at``, no resolution
    attestation, no score credit. The issue is held for the operator
    (reopen, or confirm via ``--resolve-missing --attest``) instead of being
    declared fixed on the strength of an omission. Quarantined ids are reported per
    dimension in ``diff["quarantined_details"]`` /
    ``diff["quarantine_by_dimension"]`` and counted in
    ``diff["quarantined"]`` - never in ``auto_resolved``.
    """
    work_items = work_items_of(state) or coerce_mapping(state.get("issues"))
    state["work_items"] = work_items
    state["issues"] = work_items
    diff.setdefault("auto_resolved", 0)
    if disposition != "quarantined":
        diff.setdefault("resolved_details", [])
        if outcome_key != "auto_resolved":
            cast(dict, diff).setdefault(outcome_key, 0)
    for issue_id, issue in work_items.items():
        if issue_id in new_ids:
            continue
        # A quarantined row is still disposable — a later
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
        issue.pop("resolution_kind", None)
        issue["resolution_attestation"] = {
            "kind": attestation_kind,
            "text": attestation_text if attestation_text is not None else note,
            "attested_at": now,
            "scan_verified": False,
        }
        if outcome_key == "auto_resolved":
            diff["auto_resolved"] += 1
        else:
            diff_map = cast(dict, diff)
            diff_map[outcome_key] = int(diff_map.get(outcome_key, 0) or 0) + 1
        resolved_details = diff.get("resolved_details")
        if isinstance(resolved_details, list):
            detail = issue.get("detail") if isinstance(issue.get("detail"), dict) else {}
            resolved_details.append(
                {
                    "id": str(issue_id),
                    "dimension": str(detail.get("dimension", "")),
                    "identifier": str(issue_id).rsplit("::", 1)[-1],
                    "via": via or attestation_kind,
                }
            )
