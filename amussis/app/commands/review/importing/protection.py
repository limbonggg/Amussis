"""Protection-record reads for review imports.

An import writes state, and the plan's user-held review ids are the set it
must never auto-resolve. Reading that record from an earlier snapshot (or
leniently) widens the write, so the read lives here as one enforcement helper
shared by the import command.
"""

from __future__ import annotations

from collections.abc import Mapping

from amussis.base.exception_sets import PlanGateBlockedError
from amussis.engine.plan_triage import (
    ProtectedIdsCorrupt,
    protection_refusal_detail,
    require_protected_review_issue_ids,
)


def _protected_review_issue_ids_for_import(
    document: Mapping[str, object] | None,
) -> set[str]:
    """Return user-held review IDs that an import must never auto-resolve.

    An import writes: every open holistic issue the payload no longer mentions
    is moved to ``auto_resolved`` unless it is in this set. Reading the record
    leniently would turn an unreadable record into an empty set, so the exact
    issues the user held would be resolved by a re-import. This is therefore an
    enforcement read: a corrupt record refuses the command instead of widening
    the write.

    Read the plan from the document the mutator was handed, never from an
    earlier snapshot: ``plan protect`` commits through the same unified-document
    lock, so a set read before the lock can miss a hold that landed in between
    and auto-resolve the freshly pinned item. Inside the mutator the document is
    the locked one, and its embedded ``plan`` is current.

    The corruption check runs first, so a plan holding nothing but the record
    (or its corruption marker) still refuses. There is deliberately no
    liveness short-circuit: ``has_living_plan`` answers "does this plan have
    queue, overrides or clusters", which is not the same question as "does
    this plan hold protected ids". A plan holding only
    ``protected_review_issue_ids`` is inert by that definition, and reading it
    as empty resolves exactly the issues the user pinned — measured: the held
    issue comes back ``fixed`` after an import that omits it.
    """
    plan = document.get("plan") if isinstance(document, Mapping) else None
    try:
        return require_protected_review_issue_ids(plan)
    except ProtectedIdsCorrupt as exc:
        raise PlanGateBlockedError(
            "Cannot import review results: "
            f"{protection_refusal_detail(exc.detail)} Nothing was imported."
        ) from exc


__all__ = ["_protected_review_issue_ids_for_import"]
