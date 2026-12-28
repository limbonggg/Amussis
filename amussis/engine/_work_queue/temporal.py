"""Temporal provenance for work-queue items.

An open item can be in the queue for two very different reasons: it has
never been resolved and has simply sat open since it was first seen, or
it was resolved and later came back. ``reopen_count`` and ``first_seen``
already persisted that distinction, but no surface derived or displayed
it, and the *moment* of the latest reopen was nowhere in state: a scan
reopen only refreshed ``last_seen`` (which every scan refreshes for
every seen item) and rewrote the note. This module is the single
derivation both the ``next`` surfaces and the narrative layer read, so
the label an agent sees and the JSON it parses cannot drift apart.

The one persisted addition is ``last_reopened_at``, stamped by every
reopen door (scan merge, manual reopen, holistic import) beside the
existing ``reopen_count`` increment. Rows reopened before the stamp
existed keep ``reopen_count > 0`` with no timestamp; their provenance
still reads as reopened, and the missing moment is reported as
unknown rather than back-filled with ``last_seen``/``first_seen``,
which would fabricate a reopen date.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from amussis.base.coercions import coerce_count, coerce_text

NEVER_RESOLVED = "never_resolved"
REOPENED = "reopened"


def _attested_reopen_at(item: Mapping[str, Any]) -> str | None:
    attestation = item.get("resolution_attestation")
    if not isinstance(attestation, dict) or attestation.get("kind") != "manual_reopen":
        return None
    attested_at = attestation.get("attested_at")
    if isinstance(attested_at, str) and attested_at:
        return attested_at
    return None


def _text_or_none(value: object) -> str | None:
    return coerce_text(value) or None


def item_temporal(item: Mapping[str, Any]) -> dict[str, Any]:
    """Derive the temporal provenance block for one queue item.

    ``provenance`` is ``"reopened"`` exactly when ``reopen_count`` is
    positive, ``"never_resolved"`` otherwise. ``last_reopened_at`` is
    the persisted stamp when one exists (scan/manual/import reopen
    doors stamp it); a legacy reopen recorded before the stamp reads
    ``None`` — the fact of the reopen is known, its moment is not, and
    guessing it from ``last_seen`` would misdate it whenever a later
    scan merely re-saw the item. ``first_seen``/``last_seen`` pass
    through as recorded (empty when absent or corrupt).
    """
    reopen_count = coerce_count(item.get("reopen_count")) or 0
    last_reopened_at = _text_or_none(item.get("last_reopened_at"))
    if last_reopened_at is None and reopen_count > 0:
        last_reopened_at = _attested_reopen_at(item)
    return {
        "provenance": REOPENED if reopen_count > 0 else NEVER_RESOLVED,
        "first_seen": _text_or_none(item.get("first_seen")),
        "last_seen": _text_or_none(item.get("last_seen")),
        "last_reopened_at": last_reopened_at,
        "reopen_count": reopen_count,
    }


def temporal_label(temporal: Mapping[str, Any]) -> str:
    """One-line human label for a derivation from :func:`item_temporal`."""
    first_seen = temporal.get("first_seen")
    if temporal.get("provenance") == REOPENED:
        reopened_at = temporal.get("last_reopened_at")
        label = f"Reopened ×{temporal.get('reopen_count', 0)}"
        if reopened_at:
            label += f" (last {reopened_at})"
        if first_seen:
            label += f"; first seen {first_seen}"
        return label
    if first_seen:
        return f"Open since {first_seen} (never resolved)"
    return "Open (never resolved)"


__all__ = [
    "NEVER_RESOLVED",
    "REOPENED",
    "item_temporal",
    "temporal_label",
]
