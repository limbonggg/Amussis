"""User-owned review issue exclusions for triage automation.

Protected review IDs remain open in state and may remain in user-owned plan
clusters.  They are deliberately outside automated triage scope; protection is
not a skip, resolution, or disposition.
"""

from __future__ import annotations
from collections.abc import Iterable, Mapping, MutableMapping
from dataclasses import dataclass
from typing import cast

from amussis.base.enums import Status
PROTECTED_REVIEW_ISSUE_IDS_KEY = "protected_review_issue_ids"

REVIEW_PROTECTION_PREFIXES = ("review::", "concerns::")


EPIC_TRIAGE_META_CORRUPT_KEY = "epic_triage_meta_corrupt"

from amussis.engine._plan.schema.skip_policy import SYSTEM_SKIP_KINDS


class ProtectedIdsCorrupt(RuntimeError):
    """The persisted protection record exists but cannot be read.

    Raised by :func:`require_protected_review_issue_ids` so enforcement sites
    fail closed: an empty *gate* set lets automation skip or resolve
    user-protected items, which is exactly what the record exists to prevent.
    Read-only exclusion helpers keep using the lenient accessor, where an
    empty set only widens a display scope.
    """

    def __init__(self, detail: str) -> None:
        self.detail = detail
        super().__init__(f"Protected review issue record is unreadable: {detail}")


@dataclass(frozen=True)
class ProtectionState:
    """Protection ids plus whether the persisted record was readable."""

    ids: frozenset[str]
    corrupt: bool
    detail: str | None

def protection_state_from_meta(meta: object) -> ProtectionState:
    """Return the persisted protection record, flagged when unreadable.

    Distinguishes two cases a bare ``set()`` cannot: absent (correct empty
    set) and present-but-wrong-type (corrupt).
    """
    if meta is None:
        return ProtectionState(frozenset(), False, None)
    if not isinstance(meta, Mapping):
        return ProtectionState(
            frozenset(),
            True,
            f"epic_triage_meta is {type(meta).__name__}, not an object",
        )

    if PROTECTED_REVIEW_ISSUE_IDS_KEY not in meta:
        return ProtectionState(frozenset(), False, None)
    raw_ids = meta[PROTECTED_REVIEW_ISSUE_IDS_KEY]
    if not isinstance(raw_ids, list):
        return ProtectionState(
            frozenset(),
            True,
            f"{PROTECTED_REVIEW_ISSUE_IDS_KEY} is "
            f"{type(raw_ids).__name__}, not a list",
        )
    usable: list[str] = []
    for entry in raw_ids:
        if not isinstance(entry, str) or not entry.strip():
            return ProtectionState(
                frozenset(),
                True,
                f"{PROTECTED_REVIEW_ISSUE_IDS_KEY} has a "
                f"{type(entry).__name__} entry, not a non-empty string",
            )
        usable.append(entry.strip())
    return ProtectionState(frozenset(usable), False, None)


def protected_review_issue_ids_from_meta(meta: Mapping[str, object] | None) -> set[str]:
    """Return normalized user-protected review IDs from triage metadata."""
    return set(protection_state_from_meta(meta).ids)


def protection_state(plan: Mapping[str, object] | None) -> ProtectionState:
    """Return protection ids for *plan*, flagged when the record is corrupt.

    A well-formed ``protected_review_issue_ids`` list wins over a stale
    corruption marker, so re-establishing protection self-heals.
    """
    if not isinstance(plan, Mapping):
        return ProtectionState(frozenset(), False, None)
    state = protection_state_from_meta(plan.get("epic_triage_meta"))
    if state.corrupt:
        return state
    meta = plan.get("epic_triage_meta")
    if isinstance(meta, Mapping) and isinstance(
        meta.get(PROTECTED_REVIEW_ISSUE_IDS_KEY), list
    ):
        return state
    marker = plan.get(EPIC_TRIAGE_META_CORRUPT_KEY)
    if marker is not None:
        return ProtectionState(
            frozenset(),
            True,
            f"epic_triage_meta was persisted as {marker}, not an object",
        )
    return state


def protected_review_issue_ids(plan: Mapping[str, object] | None) -> set[str]:
    """Return explicit review IDs that automated triage must leave untouched."""
    return set(protection_state(plan).ids)


def guarded_protected_ids(
    plan: Mapping[str, object] | None,
    *,
    candidates: Iterable[str],
) -> set[str]:
    """Protection set for a write path that must not raise.

    :func:`require_protected_review_issue_ids` is right at a command boundary,
    where a refusal can be shown to a user. Engine helpers run inside sync and
    reconcile passes, where raising would crash a scan, so they cannot refuse.
    They consume protection as an *exclusion set for a write*: an item in the
    set is left alone. A corrupt record would otherwise empty that set and the
    very write the strict path refuses would proceed silently.

    So when the record is unreadable, over-approximate from ``candidates``:
    every review-shaped candidate counts as protected. That keeps the write
    path total while still failing closed — the over-approximation only decides
    *which* items are left alone, never that an item is safe to touch.
    """
    state = protection_state(plan)
    if not state.corrupt:
        return set(state.ids)
    return {
        issue_id
        for issue_id in candidates
        if issue_id.startswith(REVIEW_PROTECTION_PREFIXES)
    }


def protection_refusal_detail(detail: str) -> str:
    """Return the one recovery instruction every refusal site shows.

    The loader replaces a corrupt ``epic_triage_meta`` with an object and keeps
    a top-level marker, so the only step the user has to take is to re-declare
    the record. An empty list is a legitimate declaration ("nothing is
    protected"), and it is what clears the marker: the marker deliberately
    outlives a mere object repair, because triage rebuilds the meta wholesale
    and would otherwise reopen the gate on its own.
    """
    return (
        f"the protection record is unreadable ({detail}). Add a "
        f"\"{PROTECTED_REVIEW_ISSUE_IDS_KEY}\" list under \"epic_triage_meta\" "
        "in the embedded plan in state.json (an empty list is fine), then retry."
    )


def require_protected_review_issue_ids(
    plan: Mapping[str, object] | None,
) -> set[str]:
    """Strict accessor for enforcement sites: refuse on unreadable records.

    Returns the protected ids when the record is absent or well-formed, and
    raises :class:`ProtectedIdsCorrupt` when a persisted value was replaced or
    has the wrong shape. Callers convert the raise into the existing
    "Cannot skip/resolve protected review item(s)" refusal.
    """
    state = protection_state(plan)
    if state.corrupt:
        raise ProtectedIdsCorrupt(state.detail or "protection record is corrupt")
    return set(state.ids)


def _clear_disposition_entries(
    dispositions: object,
    protected_ids: set[str],
) -> tuple[set[str], set[str]]:
    """Clear protected findings from a dispositions mapping, keeping provenance."""
    acted: set[str] = set()
    automated: set[str] = set()
    if not isinstance(dispositions, MutableMapping):
        return acted, automated
    for issue_id in protected_ids:
        entry = dispositions.get(issue_id)
        if (
            isinstance(entry, Mapping)
            and entry.get("decision_source") == "observe_auto"
        ):
            automated.add(issue_id)
        if issue_id in dispositions:
            acted.add(issue_id)
        dispositions.pop(issue_id, None)
    return acted, automated


def _clear_meta_id_lists(
    meta: MutableMapping[str, object],
    protected_ids: set[str],
) -> set[str]:
    """Filter protected IDs out of the meta-owned issue id lists."""
    acted: set[str] = set()
    for key in (
        "active_triage_issue_ids",
        "undispositioned_issue_ids",
        "dismissed_ids",
    ):
        issue_ids = meta.get(key)
        if isinstance(issue_ids, list):
            acted.update(i for i in issue_ids if i in protected_ids)
            meta[key] = [
                issue_id
                for issue_id in issue_ids
                if issue_id not in protected_ids
            ]
    return acted


def _clear_skipped_entries(
    skipped: object,
    protected_ids: set[str],
) -> tuple[set[str], set[str]]:
    """Remove protected skip entries and report which ones were automated."""
    acted: set[str] = set()
    automated: set[str] = set()
    if not isinstance(skipped, MutableMapping):
        return acted, automated
    for issue_id in protected_ids:
        entry = skipped.get(issue_id)
        if isinstance(entry, Mapping) and entry.get("kind") in SYSTEM_SKIP_KINDS:
            automated.add(issue_id)
        if issue_id in skipped:
            acted.add(issue_id)
        skipped.pop(issue_id, None)
    return acted, automated


def _strip_protected_id_lists(
    plan: MutableMapping[str, object],
    protected_ids: set[str],
) -> set[str]:
    """Remove protected IDs from queue/promoted placement in place."""
    acted: set[str] = set()
    for key in ("queue_order", "promoted_ids"):
        issue_ids = plan.get(key)
        if not isinstance(issue_ids, list):
            continue
        acted.update(i for i in issue_ids if i in protected_ids)
        issue_ids[:] = [
            issue_id
            for issue_id in issue_ids
            if issue_id not in protected_ids
        ]
    return acted


def _clear_override_cluster_refs(
    overrides: object,
    protected_ids: set[str],
) -> set[str]:
    """Clear override cluster pointers while preserving user prose."""
    acted: set[str] = set()
    if not isinstance(overrides, MutableMapping):
        return acted
    for issue_id in protected_ids:
        override = overrides.get(issue_id)
        if isinstance(override, MutableMapping):
            if override.get("cluster") is not None:
                acted.add(issue_id)
            override["cluster"] = None
    return acted


def _strip_auto_cluster_ids(
    cluster: object, protected_ids: set[str]
) -> set[str]:
    acted: set[str] = set()
    if not isinstance(cluster, MutableMapping) or not cluster.get("auto"):
        return acted
    issue_ids = cluster.get("issue_ids")
    if not isinstance(issue_ids, list):
        return acted
    acted.update(i for i in issue_ids if i in protected_ids)
    cluster["issue_ids"] = [
        issue_id
        for issue_id in issue_ids
        if issue_id not in protected_ids
    ]
    return acted


def _is_empty_auto_cluster(cluster: object) -> bool:
    return (
        isinstance(cluster, Mapping)
        and bool(cluster.get("auto"))
        and not cluster.get("issue_ids")
    )


def _clear_auto_cluster_refs(
    plan: MutableMapping[str, object],
    protected_ids: set[str],
) -> set[str]:
    """Remove protected IDs from automated clusters and reset an empty active one."""
    acted: set[str] = set()
    clusters = plan.get("clusters")
    if not isinstance(clusters, Mapping):
        return acted
    for cluster in clusters.values():
        acted.update(_strip_auto_cluster_ids(cluster, protected_ids))

    active_cluster = plan.get("active_cluster")
    active = clusters.get(active_cluster) if isinstance(active_cluster, str) else None
    if _is_empty_auto_cluster(active):
        plan["active_cluster"] = None
    return acted


def _reopen_state_issue(
    issue_map: MutableMapping[str, object],
    issue_id: str,
    automated_ids: set[str],
) -> bool:
    issue = issue_map.get(issue_id)
    if not isinstance(issue, MutableMapping):
        return False
    status = issue.get("status")
    if status == Status.TRIAGED_OUT or (
        issue_id in automated_ids and status == Status.FALSE_POSITIVE
    ):
        issue["status"] = Status.OPEN
        return True
    return False


def _reopen_in_issue_map(
    issue_map: object,
    protected_ids: set[str],
    automated_ids: set[str],
) -> set[str]:
    if not isinstance(issue_map, MutableMapping):
        return set()
    acted: set[str] = set()
    for issue_id in protected_ids:
        if _reopen_state_issue(issue_map, issue_id, automated_ids):
            acted.add(issue_id)
    return acted


def _reopen_protected_state_issues(
    state: Mapping[str, object] | None,
    protected_ids: set[str],
    automated_ids: set[str],
) -> set[str]:
    """Reopen protected state issues that were closed by automation."""
    acted: set[str] = set()
    if state is None:
        return acted
    for issue_map in (state.get("work_items"), state.get("issues")):
        acted.update(_reopen_in_issue_map(issue_map, protected_ids, automated_ids))
    return acted


def clear_protected_triage_artifacts(
    plan: Mapping[str, object],
    state: Mapping[str, object] | None = None,
) -> list[str]:
    """Remove automated plan artifacts for protected review IDs.

    Protection is an exclusion from triage, not a disposition.  When a user
    protects an ID that was previously touched by automation, clear those
    automation-owned plan entries instead of retaining or rewriting them.

    This is deliberately a sanitation boundary rather than a skip operation:
    protected IDs must not remain in execution containers that can make them
    visible to ``next``.  Manual cluster membership is retained, but automated
    cluster membership and all queue/override references are removed.

    Queue/promoted placement is stripped for every protected id
    by design: placement carries no provenance record (reorder/promote
    write none), so a protected id must not remain servable by ``next``
    under any flag. What sanitation must not destroy is user prose:
    override descriptions/notes survive with their cluster pointer
    cleared — only automation's cluster reference is removed.
    Dispositions themselves are always popped (automation bookkeeping
    by construction).

    Returns the sorted protected ids this call actually acted on — an
    id present in a cleared container or whose state status flipped to
    open. Protected ids with nothing to clear are not reported.
    """
    plan = cast(MutableMapping[str, object], plan)
    protected_ids = protected_review_issue_ids(plan)
    if not protected_ids:
        return []
    acted: set[str] = set()

    # Provenance matters only for the state-reopen half below:
    # automation-marked false_positives (observe_auto dispositions /
    # system-kind skips) reopen; user judgments stay.
    automated_ids: set[str] = set()
    meta = plan.get("epic_triage_meta")
    if isinstance(meta, MutableMapping):
        meta_acted, meta_automated = _clear_disposition_entries(
            meta.get("issue_dispositions"),
            protected_ids,
        )
        acted.update(meta_acted)
        automated_ids.update(meta_automated)
        acted.update(_clear_meta_id_lists(meta, protected_ids))

    root_acted, root_automated = _clear_disposition_entries(
        plan.get("issue_dispositions"),
        protected_ids,
    )
    acted.update(root_acted)
    automated_ids.update(root_automated)

    skipped_acted, skipped_automated = _clear_skipped_entries(
        plan.get("skipped"),
        protected_ids,
    )
    acted.update(skipped_acted)
    automated_ids.update(skipped_automated)

    acted.update(_strip_protected_id_lists(plan, protected_ids))
    acted.update(
        _clear_override_cluster_refs(plan.get("overrides"), protected_ids)
    )
    acted.update(_clear_auto_cluster_refs(plan, protected_ids))

    acted.update(
        _reopen_protected_state_issues(state, protected_ids, automated_ids)
    )
    return sorted(acted)


__all__ = [
    "EPIC_TRIAGE_META_CORRUPT_KEY",
    "PROTECTED_REVIEW_ISSUE_IDS_KEY",
    "ProtectedIdsCorrupt",
    "REVIEW_PROTECTION_PREFIXES",
    "ProtectionState",
    "clear_protected_triage_artifacts",
    "protected_review_issue_ids",
    "guarded_protected_ids",
    "protected_review_issue_ids_from_meta",
    "protection_refusal_detail",
    "protection_state",
    "protection_state_from_meta",
    "require_protected_review_issue_ids",
]
