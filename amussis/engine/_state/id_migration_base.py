"""Shared id-rename helpers for the state migration modules.

Lives apart from :mod:`id_migration` and :mod:`id_migration_security` so both
can rewrite references without importing each other: the arch ratchet budgets
runtime cycles, and the security re-key is a one-way dependency of the
general ladder.
"""

from __future__ import annotations

from collections.abc import MutableMapping
from typing import Any


def rekey_state_refs(
    state: MutableMapping[str, Any],
    rename: dict[str, str],
) -> set[str]:
    """Rewrite state-side id references; return the old ids actually rewritten."""
    changed: set[str] = set()

    def _mapped(value: object) -> object:
        if isinstance(value, str):
            new = rename.get(value)
            if new is not None and new != value:
                changed.add(value)
                return new
        return value

    dismissals = state.get("concern_dismissals")
    if isinstance(dismissals, dict):
        for entry in dismissals.values():
            if isinstance(entry, dict):
                sources = entry.get("source_issue_ids")
                if isinstance(sources, list):
                    entry["source_issue_ids"] = [_mapped(s) for s in sources]
    items = state.get("work_items")
    if not isinstance(items, dict):
        return changed
    for item in items.values():
        if not isinstance(item, dict):
            continue
        detail = item.get("detail")
        if isinstance(detail, dict):
            merged = detail.get("merged_from")
            if isinstance(merged, list):
                detail["merged_from"] = [_mapped(m) for m in merged]
        attestation = item.get("resolution_attestation")
        if isinstance(attestation, dict):
            into = attestation.get("merged_into")
            if isinstance(into, str) and into in rename:
                new = rename[into]
                if new != into:
                    attestation["merged_into"] = new
                    changed.add(into)
    return changed


__all__ = ["rekey_state_refs"]
