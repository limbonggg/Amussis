"""Skip/unskip mutations for plan operations."""

from __future__ import annotations

from amussis.engine._plan.operations.lifecycle import clear_focus_if_cluster_empty
from amussis.engine._plan.operations.queue import remove_id_from_lists
from amussis.base.coercions import coerce_mapping
from amussis.engine._plan.operations.promoted_ids import prune_promoted_ids
from amussis.engine.contracts.plan_types import (
    PlanModel,
    SkipEntry,
)
from amussis.engine._plan.schema import ensure_plan_defaults
from amussis.engine._plan.schema.skip_policy import (
    skip_kind_needs_state_reopen,
    skip_kind_state_status,
)
from amussis.engine._plan.triage.protection import (
    clear_protected_triage_artifacts,
    guarded_protected_ids,
)
from amussis.engine.contracts.issues import utc_now


def _normalize_skip_kind(kind: str | None) -> str:
    return "temporary" if kind is None else str(kind)


def _optional_text(value: str | None) -> str | None:
    return None if value is None else str(value)


def _normalize_review_after(review_after: int | None) -> int | None:
    return review_after if isinstance(review_after, int) else None


def _normalize_scan_count(scan_count: int) -> int:
    return scan_count if isinstance(scan_count, int) else 0


def skip_items(
    plan: PlanModel,
    issue_ids: list[str],
    *,
    kind: str = "temporary",
    reason: str | None = None,
    note: str | None = None,
    attestation: str | None = None,
    review_after: int | None = None,
    scan_count: int = 0,
    allow_downgrade: bool = False,
) -> int:
    """Move issue IDs to the skipped dict. Returns count skipped.

    Re-skipping an id that already carries a durable disposition
    (permanent / false_positive) with a lesser kind is a downgrade of a
    deliberate user judgment: refused with ``ValueError`` unless
    ``allow_downgrade`` is set explicitly. Lateral durable re-skip
    (wontfix ↔ false_positive) is allowed with the caller's own note /
    attestation gates (enforced at the command layer).
    """
    kind_value = _normalize_skip_kind(kind)
    reason_value = _optional_text(reason)
    note_value = _optional_text(note)
    attestation_value = _optional_text(attestation)
    review_after_value = _normalize_review_after(review_after)
    scan_count_value = _normalize_scan_count(scan_count)
    ensure_plan_defaults(plan)
    clear_protected_triage_artifacts(plan)
    protected_ids = guarded_protected_ids(plan, candidates=issue_ids)
    issue_ids = [issue_id for issue_id in issue_ids if issue_id not in protected_ids]
    if not allow_downgrade:
        _refuse_durable_downgrade(plan, issue_ids, kind_value)
    now = utc_now()
    count = 0
    skipped: dict[str, SkipEntry] = plan["skipped"]
    skip_set = set(issue_ids)
    prune_promoted_ids(plan, skip_set)
    for fid in issue_ids:
        remove_id_from_lists(plan, fid)
        skipped[fid] = {
            "issue_id": fid,
            "kind": kind_value,
            "reason": reason_value,
            "note": note_value,
            "attestation": attestation_value,
            "created_at": now,
            "review_after": review_after_value,
            "skipped_at_scan": scan_count_value,
        }
        count += 1
    clear_focus_if_cluster_empty(plan)
    return count


def _is_durable_skip_kind(kind: str) -> bool:
    return skip_kind_state_status(kind) in ("wontfix", "false_positive")


def _refuse_durable_downgrade(
    plan: PlanModel, issue_ids: list[str], new_kind: str
) -> None:
    """Refuse silently downgrading a durable skip to a lesser kind."""
    if _is_durable_skip_kind(new_kind):
        return
    skipped = coerce_mapping(plan["skipped"])
    downgrades = [
        fid
        for fid in issue_ids
        if fid in skipped
        and _is_durable_skip_kind(str(coerce_mapping(skipped.get(fid)).get("kind", "")))
    ]
    if downgrades:
        raise ValueError(
            "Cannot downgrade durable skip disposition(s) "
            + ", ".join(sorted(downgrades))
            + " to kind "
            + repr(new_kind)
            + " without allow_downgrade=True (durable dispositions are "
            "deliberate user judgments; unskip with --force first if you "
            "mean to reopen them)."
        )


def _is_protected_skip(entry: SkipEntry) -> bool:
    """A skip is protected if it was permanent/false_positive AND has a note.

    Protected skips represent deliberate human judgment and should not be
    silently undone by bulk unskip operations.
    """
    kind = str(entry.get("kind", ""))
    has_note = bool(entry.get("note", ""))
    return kind in ("permanent", "false_positive") and has_note


def unskip_items(
    plan: PlanModel,
    issue_ids: list[str],
    *,
    include_protected: bool = False,
) -> tuple[int, list[str], list[str]]:
    """Bring issue IDs back from skipped to the end of queue_order.

    Returns ``(count_unskipped, permanent_ids_needing_state_reopen, protected_ids_kept)``
    where the second list contains IDs that were permanent or false_positive
    and need their state-layer status reopened by the caller, and the third
    list contains protected IDs that were NOT unskipped (unless
    ``include_protected=True``).
    """
    ensure_plan_defaults(plan)
    clear_protected_triage_artifacts(plan)
    count = 0
    need_reopen: list[str] = []
    protected_kept: list[str] = []
    skipped: dict[str, SkipEntry] = plan["skipped"]
    protected_ids = guarded_protected_ids(plan, candidates=issue_ids)
    for fid in issue_ids:
        if fid in protected_ids:
            protected_kept.append(fid)
            continue
        entry = skipped.get(fid)
        if entry is None:
            continue
        if not include_protected and _is_protected_skip(entry):
            protected_kept.append(fid)
            continue
        skipped.pop(fid)
        if skip_kind_needs_state_reopen(str(entry.get("kind", ""))):
            need_reopen.append(fid)
        if fid not in plan["queue_order"]:
            plan["queue_order"].append(fid)
        count += 1
    return count, need_reopen, protected_kept


def resurface_stale_skips(
    plan: PlanModel, current_scan_count: int
) -> list[str]:
    """Move temporary skips past their review_after threshold back to queue.

    Returns list of resurfaced issue IDs.
    """
    ensure_plan_defaults(plan)
    clear_protected_triage_artifacts(plan)
    skipped: dict[str, SkipEntry] = plan["skipped"]
    protected_ids = guarded_protected_ids(plan, candidates=list(skipped))
    resurfaced: list[str] = []
    for fid in list(skipped):
        if fid in protected_ids:
            continue
        entry = skipped[fid]
        if entry.get("kind") != "temporary":
            continue
        review_after = entry.get("review_after")
        if review_after is None:
            continue
        skipped_at = entry.get("skipped_at_scan", 0)
        if current_scan_count >= skipped_at + review_after:
            skipped.pop(fid)
            if fid not in plan["queue_order"]:
                plan["queue_order"].append(fid)
            resurfaced.append(fid)
    return resurfaced


def backlog_items(plan: PlanModel, issue_ids: list[str]) -> list[str]:
    """Remove from plan.skipped without adding to queue_order.

    Issues stay open in state but are no longer plan-tracked.
    Returns the IDs that were actually removed.
    """
    ensure_plan_defaults(plan)
    clear_protected_triage_artifacts(plan)
    protected_ids = guarded_protected_ids(plan, candidates=issue_ids)
    removed: list[str] = []
    for fid in issue_ids:
        if fid in protected_ids:
            continue
        if fid in plan["skipped"]:
            plan["skipped"].pop(fid)
            removed.append(fid)
    return removed


__all__ = ["backlog_items", "resurface_stale_skips", "skip_items", "unskip_items"]
