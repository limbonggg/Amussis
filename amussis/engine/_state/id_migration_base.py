"""Shared id-rename helpers for the state migration modules.

Lives apart from :mod:`id_migration` and :mod:`id_migration_security` so both
can rewrite references without importing each other: the arch ratchet budgets
runtime cycles, and the security re-key is a one-way dependency of the
general ladder.
"""

from __future__ import annotations

from collections.abc import MutableMapping
from typing import Any


def _remap_list_field(
    container: MutableMapping[str, Any],
    key: str,
    rename: dict[str, str],
    changed: set[str],
) -> None:
    values = container.get(key)
    if not isinstance(values, list):
        return
    remapped: list[object] = []
    for value in values:
        if not isinstance(value, str):
            remapped.append(value)
            continue
        new = rename.get(value)
        if new is not None and new != value:
            changed.add(value)
            remapped.append(new)
            continue
        remapped.append(value)
    container[key] = remapped


def _remap_dismissals(
    state: MutableMapping[str, Any], rename: dict[str, str], changed: set[str]
) -> None:
    dismissals = state.get("concern_dismissals")
    if not isinstance(dismissals, dict):
        return
    for entry in dismissals.values():
        if isinstance(entry, dict):
            _remap_list_field(entry, "source_issue_ids", rename, changed)


def _remap_work_item(
    item: object, rename: dict[str, str], changed: set[str]
) -> None:
    if not isinstance(item, dict):
        return
    detail = item.get("detail")
    if isinstance(detail, dict):
        _remap_list_field(detail, "merged_from", rename, changed)
    attestation = item.get("resolution_attestation")
    if not isinstance(attestation, dict):
        return
    into = attestation.get("merged_into")
    if not isinstance(into, str) or into not in rename:
        return
    new = rename[into]
    if new != into:
        attestation["merged_into"] = new
        changed.add(into)


def rekey_state_refs(
    state: MutableMapping[str, Any],
    rename: dict[str, str],
) -> set[str]:
    """Rewrite state-side id references; return the old ids actually rewritten."""
    changed: set[str] = set()
    _remap_dismissals(state, rename, changed)
    items = state.get("work_items")
    if not isinstance(items, dict):
        return changed
    for item in items.values():
        _remap_work_item(item, rename, changed)
    return changed


__all__ = ["rekey_state_refs"]
