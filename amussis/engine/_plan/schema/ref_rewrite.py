"""One-time v3 -> v4 live plan-ref rewrite (identity contract §6.2).

The state ladder (``engine/_state/schema.py``) re-keys work-item ids; this
module applies the SAME rename map to every live plan reference so the two
documents never disagree. Pure rename: dispositions travel with their ids,
nothing is resolved or completed here (completion authority stays with
explicit user actions). Historical logs (``execution_log``, ``commit_log``)
are append-only and deliberately NOT rewritten — their ids describe the
past state; orphaned refs there are inert display data.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from amussis.base.coercions import coerce_mapping

# (mapping, field) pairs rewritten in place, after the mapping itself is
# re-keyed. ``cluster`` pointers only move when the stored value is itself
# one of the renamed ids — cluster names (``epic/...``) are not ids.
_ENTRY_FIELDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("skipped", ("issue_id",)),
    ("overrides", ("issue_id", "cluster")),
    ("superseded", ("original_id", "remapped_to")),
)

# List-valued entry fields rewritten alongside ``_ENTRY_FIELDS``.
_ENTRY_LIST_FIELDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("superseded", ("candidates",)),
)

_ID_LISTS: tuple[str, ...] = (
    "queue_order",
    "deferred",
    "promoted_ids",
    "uncommitted_issues",
)

_META_ID_LISTS: tuple[str, ...] = (
    "triaged_ids",
    "synthesized_ids",
    "dismissed_ids",
    "undispositioned_issue_ids",
    "active_triage_issue_ids",
    "protected_review_issue_ids",
)

_META_CONTAINERS: tuple[str, ...] = ("epic_triage_meta", "epic_synthesis_meta")


def _rekey_list(values: Any, rename: Callable[[str], str]) -> list[Any] | None:
    """Return the renamed id list, or None when the value is not a list."""
    if not isinstance(values, list):
        return None
    return [rename(v) if isinstance(v, str) else v for v in values]


def _rewrite_list_field(
    container: dict[str, Any],
    field: str,
    rename: Callable[[str], str],
) -> None:
    """Rewrite one id-list field in place when it holds a list."""
    rewritten = _rekey_list(container.get(field), rename)
    if rewritten is not None:
        container[field] = rewritten


def _rename_entry_fields(
    entry: object, fields: tuple[str, ...], rename: Callable[[str], str]
) -> None:
    if not isinstance(entry, dict):
        return
    for field in fields:
        value = entry.get(field)
        if isinstance(value, str) and value:
            entry[field] = rename(value)


def _rewrite_id_map(
    container: dict[str, Any],
    fields: tuple[str, ...],
    rename: Callable[[str], str],
) -> None:
    """Re-key an id-keyed map in place and rewrite its id-valued fields."""
    renamed: dict[str, Any] = {}
    for key, entry in list(container.items()):
        new_key = rename(key) if isinstance(key, str) else key
        _rename_entry_fields(entry, fields, rename)
        renamed[new_key] = entry
    container.clear()
    container.update(renamed)


def _rewrite_entry_list_fields(
    container: dict[str, Any],
    fields: tuple[str, ...],
    rename: Callable[[str], str],
) -> None:
    """Rewrite list-valued id fields on each entry in *container*."""
    for entry in container.values():
        if not isinstance(entry, dict):
            continue
        for field in fields:
            rewritten = _rekey_list(entry.get(field), rename)
            if rewritten is not None:
                entry[field] = rewritten


def _rewrite_ledger_entry_issue_id(
    entry: object, rename: Callable[[str], str]
) -> None:
    if not isinstance(entry, dict):
        return
    issue_id = entry.get("issue_id")
    if isinstance(issue_id, str) and issue_id:
        entry["issue_id"] = rename(issue_id)


def _rewrite_ledger_issue_ids(ledger: object, rename: Callable[[str], str]) -> None:
    if not isinstance(ledger, list):
        return
    for entry in ledger:
        _rewrite_ledger_entry_issue_id(entry, rename)


def rewrite_triage_stage_refs(stage: dict[str, Any],
                              rename: Callable[[str], str]) -> None:
    """Rewrite cited ids and ledger issue refs inside one stage payload.

    Ledger ``target`` values name clusters, not issues, and stay put.
    """
    _rewrite_list_field(stage, "cited_ids", rename)
    _rewrite_ledger_issue_ids(stage.get("disposition_ledger"), rename)


def _rewrite_meta_id_lists(meta: dict[str, Any], rename: Callable[[str], str]) -> None:
    for key in _META_ID_LISTS:
        _rewrite_list_field(meta, key, rename)


def _rewrite_meta_dispositions(
    meta: dict[str, Any], rename: Callable[[str], str]
) -> None:
    dispositions = meta.get("issue_dispositions")
    if isinstance(dispositions, dict):
        _rewrite_id_map(dispositions, (), rename)


def _rewrite_stage_map(stages: object, rename: Callable[[str], str]) -> None:
    if not isinstance(stages, dict):
        return
    for stage in stages.values():
        if isinstance(stage, dict):
            rewrite_triage_stage_refs(stage, rename)


def _rewrite_meta_stages(meta: dict[str, Any], rename: Callable[[str], str]) -> None:
    _rewrite_stage_map(meta.get("triage_stages"), rename)
    last_triage = meta.get("last_triage")
    if isinstance(last_triage, dict):
        _rewrite_stage_map(last_triage.get("stages"), rename)


def _rewrite_meta_defer_state(
    meta: dict[str, Any], rename: Callable[[str], str]
) -> None:
    # ``triage_defer_state.deferred_review_ids`` is the durable deferred
    # review-id set (sync/defer_policy.next_defer_state); rewritten like
    # every other live id list. Stale queue-shaped keys are not read there.
    defer_state = meta.get("triage_defer_state")
    if isinstance(defer_state, dict):
        _rewrite_list_field(defer_state, "deferred_review_ids", rename)


def rewrite_meta_refs(meta: dict[str, Any],
                      rename: Callable[[str], str]) -> None:
    """Rewrite every live id surface inside one epic-triage meta block."""
    _rewrite_meta_id_lists(meta, rename)
    _rewrite_meta_dispositions(meta, rename)
    _rewrite_meta_stages(meta, rename)
    _rewrite_meta_defer_state(meta, rename)


def _rewrite_plan_id_lists(plan: dict[str, Any],
                           rename: Callable[[str], str]) -> None:
    """Rewrite the top-level id lists in ``plan``."""
    for key in _ID_LISTS:
        _rewrite_list_field(plan, key, rename)


def _rewrite_plan_entry_maps(plan: dict[str, Any],
                             rename: Callable[[str], str]) -> None:
    """Re-key and rewrite the top-level id-keyed entry maps."""
    for container_key, fields in _ENTRY_FIELDS:
        container = plan.get(container_key)
        if isinstance(container, dict):
            _rewrite_id_map(container, fields, rename)
    for container_key, fields in _ENTRY_LIST_FIELDS:
        container = plan.get(container_key)
        if isinstance(container, dict):
            _rewrite_entry_list_fields(container, fields, rename)


def _rewrite_plan_cluster(cluster: dict[str, Any],
                          rename: Callable[[str], str]) -> None:
    """Rewrite issue references inside one cluster and its action steps."""
    _rewrite_list_field(cluster, "issue_ids", rename)
    steps = cluster.get("action_steps")
    if isinstance(steps, list):
        for step in steps:
            if isinstance(step, dict):
                _rewrite_list_field(step, "issue_refs", rename)


def _rewrite_plan_clusters(plan: dict[str, Any],
                           rename: Callable[[str], str]) -> None:
    """Rewrite issue references across every cluster in ``plan``."""
    clusters = coerce_mapping(plan.get("clusters"))
    for cluster in clusters.values():
        if isinstance(cluster, dict):
            _rewrite_plan_cluster(cluster, rename)


def _rewrite_plan_meta(plan: dict[str, Any],
                       rename: Callable[[str], str]) -> None:
    """Rewrite every non-empty epic-triage meta block in ``plan``."""
    for key in _META_CONTAINERS:
        meta = coerce_mapping(plan.get(key))
        if meta:
            rewrite_meta_refs(meta, rename)


def rewrite_plan_refs(plan: dict[str, Any],
                      rename: Callable[[str], str]) -> None:
    """Apply ``rename`` to every live issue-id reference in ``plan``.

    Contract for ``rename``: it MUST be the map-based callable built by
    :func:`amussis.engine._state.rename_map.v4_rename_for` (exact map hits
    for ids present in the v3 state, the pure re-key rule only as a
    fallback while the on-disk document is still v3, identity otherwise).
    Because the map is keyed on real v3 ids, synthetic ids
    (``triage::``/``workflow::``/``subjective::``/``strategy::``), cluster
    names and short refs pass through unchanged. Deliberate decisions:
    ``cited_ids`` is rewritten as LIVE (it feeds triage-stage consumers by
    id); ``execution_log`` and ``commit_log`` stay historical and untouched.
    Called inside a state+plan transaction next to the state re-key, so a
    failed write rolls BOTH documents back.
    """
    _rewrite_plan_id_lists(plan, rename)
    _rewrite_plan_entry_maps(plan, rename)
    _rewrite_plan_clusters(plan, rename)
    _rewrite_plan_meta(plan, rename)


__all__ = [
    "rewrite_meta_refs",
    "rewrite_plan_refs",
    "rewrite_triage_stage_refs",
]
