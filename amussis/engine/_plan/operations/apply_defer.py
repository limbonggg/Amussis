"""Defer materialization for the plan-apply door.

Apply ``defer`` is the interactive temporary skip reached through a
payload, and it must behave like one everywhere the interactive door
(``plan skip``) does:

* bulk deferrals (>5 distinct items in one payload) require an
  explicit ``confirm: true`` plus a ``reason`` on every defer action
  — the interactive bulk-skip guard, mirrored for the population
  SKILL.md routes to apply;
* defer and cluster on the same id in one payload are contradictory
  placements and are refused pre-materialization, never resolved by
  action order;
* a deferral lands as a temporary skip stamped at the current scan
  count, preserving an existing entry's reason/attestation/
  review_after unless the payload supplies new ones, and — when the
  caller supplies the state document (the transactional door always
  does) — flips the state work item to ``deferred`` exactly like the
  interactive door, so ``plan unskip`` reopens it the same way.
"""

from __future__ import annotations

from typing import Any, cast

from amussis.base.coercions import coerce_mapping
from amussis.base.enums import Status
from amussis.base.exception_sets import PlanGateBlockedError
from amussis.engine._plan.operations.queue import remove_queue_entries
from amussis.engine._plan.operations.skip import skip_items
from amussis.engine._plan.operations.workflow_resolution import lifecycle_scan_count
from amussis.engine.contracts.plan_types import PlanModel
from amussis.engine.contracts.state_types import StateModel

APPLY_BULK_DEFER_THRESHOLD = 5

# Per-id payload-supplied deferral text. A field stays ``None`` until
# some defer action for the id supplies it, which is also the signal
# for "preserve the existing skip entry's value".
DeferDetails = dict[str, dict[str, "str | None"]]

_DEFER_TEXT_FIELDS = ("note", "reason", "attestation")


def _is_confirmed_defer(entry: dict[str, Any]) -> bool:
    return (
        entry.get("confirm") is True
        and isinstance(entry.get("reason"), str)
        and bool(entry["reason"].strip())
    )


def _action_ids(actions: list[dict[str, Any]], kind: str) -> set[str]:
    ids: set[str] = set()
    for entry in actions:
        if entry.get("action") == kind:
            ids.update(cast(list[str], entry["ids"]))
    return ids


def refuse_defer_cluster_conflict(actions: list[dict[str, Any]]) -> None:
    """Refuse defer+cluster on one id before anything materializes.

    Deferrals live outside the document during the action loop, so a
    later cluster action cannot see them as skipped and re-queues the
    id — the defer note silently evaporates while the summary claims
    both actions applied. Precedence is not silently chosen.
    """
    overlap = sorted(_action_ids(actions, "defer") & _action_ids(actions, "cluster"))
    if overlap:
        raise PlanGateBlockedError(
            "Cannot defer and cluster the same id(s) in one apply "
            f"payload: {', '.join(overlap)}. Defer and cluster are "
            "contradictory placements for one item; split them into "
            "separate payloads so each id is deferred or clustered, "
            "not both."
        )


def refuse_bulk_defer(actions: list[dict[str, Any]]) -> None:
    """Mirror the interactive bulk-skip guard for apply deferrals.

    More than ``APPLY_BULK_DEFER_THRESHOLD`` distinct deferred items
    in one payload require ``confirm: true`` and a non-empty
    ``reason`` on every defer action.
    """
    deferred = _action_ids(actions, "defer")
    if len(deferred) <= APPLY_BULK_DEFER_THRESHOLD:
        return
    unconfirmed = [
        index
        for index, entry in enumerate(actions)
        if entry.get("action") == "defer" and not _is_confirmed_defer(entry)
    ]
    if unconfirmed:
        raise PlanGateBlockedError(
            f"Bulk defer of {len(deferred)} item(s) requires "
            '"confirm": true and a non-empty "reason" on every defer '
            "action (mirrors the `plan skip` bulk guard for more than "
            f"{APPLY_BULK_DEFER_THRESHOLD} items). Unconfirmed defer "
            f"action(s): {', '.join(f'actions[{i}]' for i in unconfirmed)}. "
            "Add confirm + reason, or split the deferrals across "
            f"separate payloads of at most {APPLY_BULK_DEFER_THRESHOLD} "
            "items each."
        )


def materialize_defer(
    plan: PlanModel,
    entry: dict[str, Any],
    pending_deferred: list[str],
    deferred_details: DeferDetails,
) -> None:
    ids = cast(list[str], entry["ids"])
    remove_queue_entries(plan, list(ids))
    for issue_id in ids:
        if issue_id not in pending_deferred:
            pending_deferred.append(issue_id)
        detail = deferred_details.setdefault(
            issue_id, {"note": None, "reason": None, "attestation": None}
        )
        for field in _DEFER_TEXT_FIELDS:
            value = entry.get(field)
            if value is not None:
                detail[field] = str(value)
    # Every operation re-runs ensure_plan_defaults, which migrates a
    # non-empty deferred list into temporary skips. Pending deferrals
    # therefore live outside the document until finalization, so a
    # later action in this same payload cannot migrate them mid-apply.
    plan["deferred"] = []


def _text_or(supplied: str | None, existing: object) -> str | None:
    if supplied is not None:
        return supplied
    return existing if isinstance(existing, str) else None


def _int_or_none(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _scan_stamp(current: int | None, existing: object) -> int:
    # With a state document the stamp is the current scan total,
    # exactly like the interactive door. Without one no current scan
    # is known, so an existing entry keeps its stamp instead of being
    # zeroed; a brand-new entry gets the legacy 0.
    if current is not None:
        return current
    preserved = _int_or_none(existing)
    return preserved if preserved is not None else 0


def _flip_state_deferred(
    state: StateModel,
    newly_deferred: list[str],
    deferred_details: DeferDetails,
) -> None:
    """Flip state work items to ``deferred`` like ``plan skip`` does.

    The import stays local so loading the apply surface never pulls
    the state-resolution stack. Grouped by (note, attestation) so the
    batch resolution runs once per distinct text, mirroring the
    interactive door's single ``resolve_issue_ids`` call.
    """
    from amussis.state_ops import resolve_issue_ids

    grouped: dict[tuple[str, str | None], list[str]] = {}
    for issue_id in newly_deferred:
        detail = deferred_details[issue_id]
        key = (detail["note"] or "", detail["attestation"])
        grouped.setdefault(key, []).append(issue_id)
    for (note, attestation), ids in grouped.items():
        resolve_issue_ids(state, ids, Status.DEFERRED, note, attestation=attestation)


def _finalize_deferred_issue(
    plan: PlanModel,
    issue_id: str,
    detail: dict[str, str | None],
    existing: dict[str, Any],
    *,
    current_scan: int | None,
) -> None:
    try:
        skipped = skip_items(
            plan,
            [issue_id],
            kind="temporary",
            reason=_text_or(detail["reason"], existing.get("reason")),
            note=_text_or(detail["note"], existing.get("note")),
            attestation=_text_or(
                detail["attestation"], existing.get("attestation")
            ),
            review_after=_int_or_none(existing.get("review_after")),
            scan_count=_scan_stamp(
                current_scan, existing.get("skipped_at_scan")
            ),
        )
    except ValueError as exc:
        raise PlanGateBlockedError(str(exc)) from exc
    if skipped != 1:
        raise PlanGateBlockedError(
            f"protected review item refuses a defer: {issue_id}"
        )


def finalize_deferred(
    plan: PlanModel,
    pending_deferred: list[str],
    deferred_details: DeferDetails,
    *,
    queued_final: set[str],
    state: StateModel | None,
) -> None:
    """Land every payload deferral as a temporary skip in *plan*.

    Ids a later ``queue`` action re-queued are left queued (the queue
    action already popped their details). Finalization goes through
    ``skip_items`` per id so protected/durable refusals keep their
    existing shapes, then flips state when the caller supplied it —
    before reconcile, so reconcile reads the deferred statuses.
    Finalized ids are removed from *pending_deferred*; pre-existing
    legacy deferred ids that no defer action targeted ride the
    deferred list to the save-time migration, untouched.
    """
    current_scan = lifecycle_scan_count(state) if state is not None else None
    skipped_map = coerce_mapping(plan.get("skipped"))
    newly_deferred: list[str] = []
    for issue_id, detail in deferred_details.items():
        if issue_id in queued_final or issue_id not in pending_deferred:
            continue
        existing = coerce_mapping(skipped_map.get(issue_id))
        _finalize_deferred_issue(
            plan,
            issue_id,
            detail,
            existing,
            current_scan=current_scan,
        )
        pending_deferred.remove(issue_id)
        newly_deferred.append(issue_id)
    # The flip runs after the plan-side skips land and before
    # reconcile; if resolution raises (e.g. invariant validation),
    # the caller's transaction discards both documents, so no
    # half-applied deferral can persist.
    if state is not None and newly_deferred:
        _flip_state_deferred(state, newly_deferred, deferred_details)


__all__ = [
    "APPLY_BULK_DEFER_THRESHOLD",
    "DeferDetails",
    "finalize_deferred",
    "materialize_defer",
    "refuse_bulk_defer",
    "refuse_defer_cluster_conflict",
]
