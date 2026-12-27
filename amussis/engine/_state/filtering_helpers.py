"""Private helpers for state filtering, occurrence pairing, and merge edges."""

import re
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from amussis.base.coercions import coerce_mapping

OCCURRENCE_RE = re.compile(r"#(\d+)$")
DISPOSITION_STATUSES = frozenset({"wontfix", "false_positive"})


def strip_occurrence(segment: str) -> str:
    """Drop a trailing occurrence suffix (``#2``) from one id segment."""
    return OCCURRENCE_RE.sub("", segment)


def occurrence_key(issue_id: str) -> tuple[str, int]:
    """Split an id into match unit + occurrence index (bare = 1, §4).

    ``#1`` normalizes to bare (the mint never emits it); a ``#`` without
    digits is part of the name, not a suffix."""
    m = OCCURRENCE_RE.search(issue_id)
    if m is None or int(m.group(1)) <= 1:
        return (issue_id[: m.start()] if m else issue_id), 1
    return issue_id[: m.start()], int(m.group(1))


def occurrence_groups(ids: Iterable[str]) -> dict[str, list[tuple[int, str]]]:
    """Group ids by match unit, each group sorted by occurrence index."""
    groups: dict[str, list[tuple[int, str]]] = {}
    for issue_id in ids:
        unit, index = occurrence_key(str(issue_id))
        groups.setdefault(unit, []).append((index, str(issue_id)))
    return {u: sorted(m) for u, m in groups.items()}


def disposition_issue_ids(existing: Mapping[str, Any]) -> set[str]:
    """Ids of dict records that carry an operator disposition status."""
    return {
        oid
        for oid, rec in existing.items()
        if isinstance(rec, dict)
        and isinstance(rec.get("status"), str)
        and rec.get("status") in DISPOSITION_STATUSES
    }


def occurrence_unit_pairs(
    incoming: list[tuple[int, str]],
    members: list[tuple[int, str]],
    disposition_ids: set[str],
) -> list[tuple[str, str]]:
    """Pair old occurrence ids with incoming ids for one match unit."""
    shrinking = len(members) > len(incoming)
    ranked = sorted(
        members,
        key=lambda member: shrinking and member[1] not in disposition_ids,
    )
    kept_ids = [mid for _index, mid in ranked[: len(incoming)]]
    new_ids = [mid for _index, mid in incoming]
    new_id_set = set(new_ids)
    kept_id_set = set(kept_ids)
    free_ids = [mid for mid in kept_ids if mid not in new_id_set]
    evicted_ids = [
        mid
        for _index, mid in members
        if mid in new_id_set and mid not in kept_id_set
    ]
    pairs = [
        *zip(kept_ids, new_ids, strict=False),
        *zip(evicted_ids, free_ids, strict=False),
    ]
    return [pair for pair in pairs if pair[0] != pair[1]]


def apply_occurrence_rekeys(existing: dict, rekeys: list[tuple[str, str]]) -> None:
    """Stage old records before writing their new ids in place."""
    staged = {old_id: existing.pop(old_id) for old_id, _new_id in rekeys}
    for old_id, new_id in rekeys:
        record = staged[old_id]
        if isinstance(record, dict):
            record["id"] = new_id
        existing[new_id] = record


def remap_record_merge_links(record: Any, mapping: dict[str, str]) -> None:
    """Rewrite merge links on one record through the occurrence re-key map."""
    if not isinstance(record, dict):
        return
    detail = record.get("detail")
    if isinstance(detail, dict):
        members = detail.get("merged_from")
        if isinstance(members, list):
            detail["merged_from"] = [
                mapping.get(member, member) if isinstance(member, str) else member
                for member in members
            ]
    attestation = record.get("resolution_attestation")
    if isinstance(attestation, dict):
        target = attestation.get("merged_into")
        if isinstance(target, str) and target in mapping:
            attestation["merged_into"] = mapping[target]


def remap_merge_group_edges(existing: dict, mapping: dict[str, str]) -> None:
    """Remap merge-group edges so the deferred-merge pass keeps the group."""
    for record in existing.values():
        remap_record_merge_links(record, mapping)


def attestation_merge_target(
    node_id: str,
    attestation: Mapping[str, Any],
    legacy_primary_of: Callable[[str], str | None] | None,
) -> str:
    """Resolve a row's attested merge target, falling back to legacy rows."""
    if attestation.get("kind") != "issue_merge":
        return ""
    target = str(attestation.get("merged_into") or "").strip()
    if not target and legacy_primary_of is not None:
        target = str(legacy_primary_of(node_id) or "").strip()
    return "" if target == node_id else target


def member_merge_links(node_id: str, detail: Mapping[str, Any]) -> list[str]:
    """Return the member ids listed on a primary row, excluding the row itself."""
    merged_from = detail.get("merged_from")
    if not isinstance(merged_from, list):
        return []
    links: list[str] = []
    for member_id in merged_from:
        if isinstance(member_id, str) and member_id != node_id:
            links.append(member_id)
    return links


def merge_links_for_node(
    node_id: str,
    node: Mapping[str, Any],
    legacy_primary_of: Callable[[str], str | None] | None,
) -> list[str]:
    """Collect both attestation and member-list merge neighbors for one row."""
    target = attestation_merge_target(
        node_id,
        coerce_mapping(node.get("resolution_attestation")),
        legacy_primary_of,
    )
    links = [target] if target else []
    links.extend(member_merge_links(node_id, coerce_mapping(node.get("detail"))))
    return links


def reachable_merge_component(
    duplicate_id: str,
    adjacency: Mapping[str, set[str]],
) -> set[str]:
    """Return every node reachable from ``duplicate_id`` in the merge graph."""
    visited: set[str] = set()
    frontier: deque[str] = deque([duplicate_id])
    while frontier:
        node_id = frontier.popleft()
        if node_id in visited:
            continue
        visited.add(node_id)
        for neighbor_id in adjacency.get(node_id, ()):
            if neighbor_id not in visited:
                frontier.append(neighbor_id)
    return visited


def is_open_unsuppressed(node: Any) -> bool:
    """Return True when a work-item row is open and not suppressed."""
    if not isinstance(node, Mapping):
        return False
    return node.get("status") == "open" and not node.get("suppressed")
