"""Merge-group restore helper for holistic review stale resolution."""

from __future__ import annotations

from typing import Any

from amussis.engine.contracts.issues import utc_now
from amussis.engine.state_api import (
    StateModel,
    merge_group_adjacency,
    merge_group_representative,
)


def _restore_reported_merged_duplicates(
    state: StateModel,
    new_ids: set[str],
    diff: dict[str, Any],
) -> None:
    """Reopen one reported duplicate per closed merge group.

    ``review --merge`` closes a duplicate as ``auto_resolved`` pointing at
    its primary. A later holistic import can re-report the duplicate while
    omitting the primary: the upsert keeps the duplicate closed because the
    primary still exists, then the stale cleanup fixes the omitted primary
    -- leaving no open representative for a finding the import still
    reports. Reconcile against the post-cleanup state: for each reported
    duplicate whose whole merge group is closed, reopen that duplicate as
    the group's stand-in, using the same reopen shape ``upsert_issues``
    uses when a primary disappears. Siblings are resolved in sequence
    against the live state, so an earlier reopened sibling represents the
    group for the later ones, and no merge attestation is ever rewritten:
    unreported duplicates stay closed, a still-represented group keeps its
    duplicates merged, and a primary that returns later finds them merged
    into itself again. Decisions are made against the group as this
    pass found it: a reopen severs the reopened row's own merge link,
    but later siblings still resolve through the pass-start edges,
    and reopens within the pass are visible to later entries.
    """
    if not new_ids:
        return
    work_items: object = state.get("work_items")
    if not isinstance(work_items, dict):
        work_items = state.get("issues")
    if not isinstance(work_items, dict):
        return

    # Legacy rows recorded the merge link only in the primary's
    # ``detail.merged_from``; mirror the upsert index (first claimant).
    legacy_primary_by_duplicate: dict[str, str] = {}
    for primary_id, primary in work_items.items():
        if not isinstance(primary, dict):
            continue
        detail = primary.get("detail")
        merged_from = detail.get("merged_from") if isinstance(detail, dict) else None
        if not isinstance(merged_from, list):
            continue
        for duplicate_id in merged_from:
            if (
                isinstance(duplicate_id, str)
                and duplicate_id
                and duplicate_id not in legacy_primary_by_duplicate
            ):
                legacy_primary_by_duplicate[duplicate_id] = str(primary_id)

    # Decide against a snapshot taken before any reopening: reopening
    # pops the attestation connecting the stand-in to its group, so
    # later siblings decided against live state could no longer reach
    # it once a refreshed primary's member list is gone too. The
    # snapshot keeps those edges; its status advances as each
    # stand-in reopens, while live rows keep the attestation pop.
    representative_state = {
        issue_id: dict(row) if isinstance(row, dict) else row
        for issue_id, row in work_items.items()
    }
    # The snapshot only advances status on reopens, so one adjacency
    # serves the whole pass.
    adjacency = merge_group_adjacency(
        representative_state, legacy_primary_by_duplicate.get
    )

    for duplicate_id in sorted(new_ids):
        duplicate = work_items.get(duplicate_id)
        if not isinstance(duplicate, dict):
            continue
        if duplicate.get("status") != "auto_resolved" or duplicate.get("suppressed"):
            continue
        attestation = duplicate.get("resolution_attestation")
        if not isinstance(attestation, dict) or attestation.get("kind") != "issue_merge":
            continue
        if merge_group_representative(
            duplicate_id,
            representative_state,
            legacy_primary_of=legacy_primary_by_duplicate.get,
            adjacency=adjacency,
        ):
            continue
        duplicate["reopen_count"] = duplicate.get("reopen_count", 0) + 1
        duplicate["last_reopened_at"] = utc_now()
        duplicate.pop("resolution_attestation", None)
        duplicate.update(
            status="open",
            resolved_at=None,
            resolution_kind=None,
            note=(
                f"Reopened (×{duplicate['reopen_count']}) "
                "— reappeared in import (was auto_resolved)"
            ),
        )
        snapshot_duplicate = representative_state.get(duplicate_id)
        if isinstance(snapshot_duplicate, dict):
            snapshot_duplicate["status"] = "open"
        diff.setdefault("reopened", 0)
        diff["reopened"] += 1


__all__ = ["_restore_reported_merged_duplicates"]
