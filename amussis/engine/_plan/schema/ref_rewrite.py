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

from amussis.base.coercions import coerce_mapping, coerce_sequence

# (mapping, field) pairs rewritten in place, after the mapping itself is
# re-keyed. ``cluster`` pointers only move when the stored value is itself
# one of the renamed ids — cluster names (``epic/...``) are not ids.
_ENTRY_FIELDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("skipped", ("issue_id",)),
    ("overrides", ("issue_id", "cluster")),
    ("superseded", ("original_id", "remapped_to")),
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


def _rewrite_id_map(
    container: dict[str, Any],
    fields: tuple[str, ...],
    rename: Callable[[str], str],
) -> None:
    """Re-key an id-keyed map in place and rewrite its id-valued fields."""
    renamed: dict[str, Any] = {}
    for key, entry in list(container.items()):
        new_key = rename(key) if isinstance(key, str) else key
        if isinstance(entry, dict):
            for field in fields:
                value = entry.get(field)
                if isinstance(value, str) and value:
                    entry[field] = rename(value)
        renamed[new_key] = entry
    container.clear()
    container.update(renamed)


def rewrite_triage_stage_refs(stage: dict[str, Any],
                              rename: Callable[[str], str]) -> None:
    """Rewrite cited ids and ledger issue refs inside one stage payload.

    Ledger ``target`` values name clusters, not issues, and stay put.
    """
    cited = _rekey_list(stage.get("cited_ids"), rename)
    if cited is not None:
        stage["cited_ids"] = cited
    ledger = stage.get("disposition_ledger")
    if isinstance(ledger, list):
        for entry in ledger:
            if isinstance(entry, dict):
                issue_id = entry.get("issue_id")
                if isinstance(issue_id, str) and issue_id:
                    entry["issue_id"] = rename(issue_id)


def rewrite_meta_refs(meta: dict[str, Any],
                      rename: Callable[[str], str]) -> None:
    """Rewrite every live id surface inside one epic-triage meta block."""
    for key in _META_ID_LISTS:
        rewritten = _rekey_list(meta.get(key), rename)
        if rewritten is not None:
            meta[key] = rewritten
    dispositions = meta.get("issue_dispositions")
    if isinstance(dispositions, dict):
        _rewrite_id_map(dispositions, (), rename)
    stages = meta.get("triage_stages")
    if isinstance(stages, dict):
        for stage in stages.values():
            if isinstance(stage, dict):
                rewrite_triage_stage_refs(stage, rename)
    last_triage = meta.get("last_triage")
    if isinstance(last_triage, dict):
        last_stages = last_triage.get("stages")
        if isinstance(last_stages, dict):
            for stage in last_stages.values():
                if isinstance(stage, dict):
                    rewrite_triage_stage_refs(stage, rename)
    # ``triage_defer_state.deferred_review_ids`` is the durable deferred
    # review-id set (sync/defer_policy.next_defer_state); rewritten like
    # every other live id list. Stale queue-shaped keys are not read there.
    defer_state = meta.get("triage_defer_state")
    if isinstance(defer_state, dict):
        for key in ("deferred_review_ids",):
            rewritten = _rekey_list(defer_state.get(key), rename)
            if rewritten is not None:
                defer_state[key] = rewritten


def rewrite_completed_cluster_refs(entry: dict[str, Any],
                                   rename: Callable[[str], str]) -> None:
    """Rewrite ids inside one archived completed-cluster record."""
    rewritten = _rekey_list(entry.get("issue_ids"), rename)
    if rewritten is not None:
        entry["issue_ids"] = rewritten
    steps = entry.get("action_steps")
    if isinstance(steps, list):
        for step in steps:
            if isinstance(step, dict):
                refs = _rekey_list(step.get("issue_refs"), rename)
                if refs is not None:
                    step["issue_refs"] = refs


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
    ``cited_ids`` and ``completed_clusters`` are rewritten as LIVE (they
    feed triage-stage consumers and prompts by id); ``execution_log`` and
    ``commit_log`` stay historical and untouched. Called inside a
    state+plan transaction next to the state re-key, so a failed write
    rolls BOTH documents back.
    """
    view = plan
    for key in _ID_LISTS:
        rewritten = _rekey_list(view.get(key), rename)
        if rewritten is not None:
            view[key] = rewritten
    for container_key, fields in _ENTRY_FIELDS:
        container = view.get(container_key)
        if isinstance(container, dict):
            _rewrite_id_map(container, fields, rename)
    clusters = coerce_mapping(view.get("clusters"))
    for cluster in clusters.values():
        if not isinstance(cluster, dict):
            continue
        ids = _rekey_list(cluster.get("issue_ids"), rename)
        if ids is not None:
            cluster["issue_ids"] = ids
        steps = cluster.get("action_steps")
        if isinstance(steps, list):
            for step in steps:
                if isinstance(step, dict):
                    refs = _rekey_list(step.get("issue_refs"), rename)
                    if refs is not None:
                        step["issue_refs"] = refs
    completed = coerce_sequence(view.get("completed_clusters"))
    for entry in completed:
        if isinstance(entry, dict):
            rewrite_completed_cluster_refs(entry, rename)
    for key in _META_CONTAINERS:
        meta = coerce_mapping(view.get(key))
        if meta:
            rewrite_meta_refs(meta, rename)


__all__ = [
    "rewrite_completed_cluster_refs",
    "rewrite_meta_refs",
    "rewrite_plan_refs",
    "rewrite_triage_stage_refs",
]
