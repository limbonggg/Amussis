"""State v3 -> v4 id re-key (identity contract §6).

Extracted from ``schema.py`` so the grandfathered ladder module does
not grow; ``schema.py`` owns the ladder.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from typing import Any

from amussis.engine._state.potential_migration import migrate_v5_to_v6
from amussis.engine._state.id_migration_base import rekey_state_refs
from amussis.engine._state.id_migration_scan import (
    fold_v4_scan_scalars,
    migrate_v4_to_v5,
    normalize_lang_scan_entry,
    normalize_v5_scan_metadata,
    validate_lang_scan_entries,
)
from amussis.engine._state.id_migration_security import (
    reconcile_security_ids,
    rekey_security_id,
)
from amussis.engine._state.versioning import declared_or_legacy_version


_DIGITS_RE = re.compile(r"^\d+$")
_OCCURRENCE_RE = re.compile(r"^#\d+$")
_KTLINT_COORD_RE = re.compile(r"^\d+:\d+$")


_LINE_MAX_DIGITS = 6


def _strip_trailing_line(name: str) -> str:
    """Drop one trailing line number: ``:digits`` (symbol+line) or ``::digits``.

    Length-guarded (≤6 digits): an all-digit 8-hex content digest (v4 tool
    smells, cppcheck) must never be mistaken for a line number — that is
    what keeps the rule idempotent on v4 ids.
    """
    head, sep, tail = name.rpartition("::")
    if sep and _DIGITS_RE.match(tail) and len(tail) <= _LINE_MAX_DIGITS:
        return head
    head, sep, tail = name.rpartition(":")
    if sep and head and _DIGITS_RE.match(tail) and len(tail) <= _LINE_MAX_DIGITS:
        return head
    return name


def _detail_of(item: dict[str, Any]) -> dict[str, Any]:
    detail = item.get("detail") if isinstance(item, dict) else None
    return detail if isinstance(detail, dict) else {}


def _rekey_structured_family(prefix: list[str], segments: list[str]) -> str | None:
    head = segments[0]
    if head == "cohesion" and len(segments) == 2:
        return "::".join(prefix + ["cohesion"])
    if (
        head == "unused_import"
        and len(segments) >= 2
        and _DIGITS_RE.match(segments[1])
    ):
        return "::".join(prefix + ["unused_import"] + segments[2:])
    if (
        head in ("empty_catch", "unreachable_code")
        and len(segments) == 2
        and _DIGITS_RE.match(segments[1])
    ):
        return "::".join(prefix + [head])
    return None


def _ktlint_message(record: dict[str, Any]) -> str | None:
    # Real ktlint parser detail is {rule, column} only — the message
    # survives on the record summary (tool phase sets summary=message).
    # Use detail.message when present, else the stored summary.
    detail = _detail_of(record)
    message = detail.get("message")
    if isinstance(message, str) and message:
        return message
    summary = record.get("summary")
    return summary if isinstance(summary, str) and summary else None


def _rekey_ktlint(
    prefix: list[str], segments: list[str], record: dict[str, Any]
) -> str | None:
    if not (
        segments[0] == "ktlint_violation"
        and len(segments) >= 3
        and _KTLINT_COORD_RE.match(segments[-1])
    ):
        return None
    message = _ktlint_message(record)
    if message:
        digest = hashlib.sha1(message.encode("utf-8")).hexdigest()[:8]
        return "::".join(prefix + segments[:-1] + [digest])
    return "::".join(prefix + segments[:-1])


def _rekey_occurrence(
    issue_id: str, prefix: list[str], segments: list[str], last: str
) -> str:
    if not segments[:-1]:
        return issue_id
    head = "::".join(prefix + segments[:-1])
    return _strip_trailing_line(head) + "::" + last


def _rekey_tool_smell(prefix: list[str], segments: list[str]) -> str | None:
    # tool smells ``{smell}::{line}::{col}?::{sha1(msg)[:8]}?``: the trailing
    # digest (when present) is already the content key — drop the numeric
    # line/col segments ahead of it, keep everything else.
    if not (
        len(segments) >= 3
        and _DIGITS_RE.match(segments[-2])
        and not _DIGITS_RE.match(segments[-1])
        and not _KTLINT_COORD_RE.match(segments[-1])
    ):
        return None
    # Covers tool smells ({smell}::{line}::[{col}::]{digest}) and the
    # 3-segment cppcheck form ({smell}::{line}::{md5[:8]}): the trailing
    # digest already IS the content key — drop the numeric segments.
    trimmed = segments[:-1]
    while len(trimmed) >= 2 and _DIGITS_RE.match(trimmed[-1]):
        trimmed = trimmed[:-1]
    return "::".join(prefix + trimmed + [segments[-1]])


def _rekey_security_v3_id(
    parts: list[str], record: dict[str, Any], issue_id: str
) -> str | None:
    if not (parts[0] == "security" and len(parts) >= 3 and parts[2] == "security"):
        return None
    # C++ security-tools records carry detail.check_id and keep their
    # dedupe token; generic/bandit records digest stored content.
    rebuilt = rekey_security_id(parts, record)
    return rebuilt or issue_id


def _v3_name_parts(
    parts: list[str],
) -> tuple[list[str], list[str], str] | None:
    name = "::".join(parts[2:])
    if not name:
        return None
    return parts[:2], name.split("::"), name


def _rekey_v3_tail(
    issue_id: str, prefix: list[str], segments: list[str], name: str
) -> str:
    last = segments[-1]
    if _OCCURRENCE_RE.match(last):
        return _rekey_occurrence(issue_id, prefix, segments, last)
    rekeyed = _rekey_tool_smell(prefix, segments)
    if rekeyed is not None:
        return rekeyed
    return "::".join(prefix + [_strip_trailing_line(name)])


def rekey_v3_id(issue_id: str, item: dict[str, Any] | None = None) -> str:
    """Map one v3 issue id to its v4 (position-free) spelling.

    Mechanical inverse of the mint table: strip one trailing ``:digits``
    from the name segment, with per-family reorders for the shapes whose
    line sat mid-name (treesitter, cohesion), the ktlint ``line:col``
    form, and the security double-path. Already-position-free ids and
    ``#N`` occurrence suffixes pass through; the function is idempotent
    on v4 ids and returns unknown shapes unchanged.
    """
    if not isinstance(issue_id, str) or "::" not in issue_id:
        return issue_id
    parts = issue_id.split("::")
    record = item if isinstance(item, dict) else {}
    security_rekeyed = _rekey_security_v3_id(parts, record, issue_id)
    if security_rekeyed is not None:
        return security_rekeyed
    name_parts = _v3_name_parts(parts)
    if name_parts is None:
        return issue_id
    prefix, segments, name = name_parts
    rekeyed = _rekey_structured_family(prefix, segments)
    if rekeyed is not None:
        return rekeyed
    rekeyed = _rekey_ktlint(prefix, segments, record)
    if rekeyed is not None:
        return rekeyed
    return _rekey_v3_tail(issue_id, prefix, segments, name)


def disambiguate_id(new_id: str, taken: set[str]) -> str:
    """Return ``new_id``, or a ``#2``/``#3``… variant free in ``taken``.

    Collision suffixing (contract §3 occurrence semantics): two v3 records
    collapsing to one v4 id (two line-only ``empty_catch`` rows in one
    file) must BOTH survive with distinct ids — dropping the loser would
    silently delete a record, its history, and its dispositions.
    """
    candidate = new_id
    index = 2
    while candidate in taken:
        candidate = f"{new_id}#{index}"
        index += 1
    return candidate


def v3_id_rename_map(items: Mapping[object, Any]) -> dict[str, str]:
    """Exact old->new map for one v3 document's work items.

    Mirrors :func:`migrate_v3_to_v4`'s pass (insertion order, ``#2`` dose
    for ids that re-key onto an already-taken spelling) so plan-ref
    rewrites and sibling absorption share one disambiguation outcome.
    """
    rename: dict[str, str] = {}
    taken: set[str] = set()
    for old_id, item in items.items():
        if not isinstance(old_id, str):
            continue
        new_id = rekey_v3_id(old_id, item if isinstance(item, dict) else {})
        # Fixed points included: a re-keyed id can land on an owned spelling.
        new_id = disambiguate_id(new_id, taken)
        taken.add(new_id)
        rename[old_id] = new_id
    return rename


def declared_version(data: dict[str, Any]) -> int:
    """Read the on-disk version as an int; unversioned payloads are v1."""
    return declared_or_legacy_version(data)


def pre_v4_id_rename_map(document: dict[str, Any]) -> dict[str, str] | None:
    """Exact rename map for a pre-v4 document, or ``None`` when >= v4.

    Every declared version below 4 reaches the v3->v4 re-key through the
    ladder (0/1/2 first pass ``migrate_state_keys``, which only renames
    the container — ``findings``/``issues`` -> ``work_items`` — never the
    ids), so the map is computed from whichever container the raw
    document carries. ``None`` is the gate: v4+ documents never re-key.
    """
    if declared_version(document) >= 4:
        return None
    for key in ("work_items", "issues", "findings"):
        raw = document.get(key)
        if isinstance(raw, dict):
            return v3_id_rename_map(raw)
    # No records container: an explicitly pre-v4 document still fires
    # (empty map -> pure-rule fallback for plan-only refs, as before),
    # but a missing/unparseable document is not evidence of pre-v4
    # records and must stay identity.
    raw_version = document.get("version")
    if isinstance(raw_version, int) and not isinstance(raw_version, bool):
        return {}
    return None


def migrate_v3_to_v4(state: dict[str, Any]) -> None:
    """Re-key every v3 work-item id to its position-free v4 spelling.

    Pure rename: statuses and dispositions travel with their records;
    nothing resolves or completes. Collisions suffix ``#2``, ``#3``… in
    insertion order (the same occurrence ordering the mint pass uses), so
    every record survives; plan refs rewrite through the same map via
    :mod:`amussis.engine._state.rename_map`.
    """
    items = state.get("work_items")
    if not isinstance(items, dict):
        return
    rename = v3_id_rename_map(items)
    rekeyed: dict[str, Any] = {}
    for old_id, item in items.items():
        new_id = rename.get(old_id, old_id) if isinstance(old_id, str) else old_id
        if isinstance(item, dict) and isinstance(new_id, str):
            item = dict(item)
            item["id"] = new_id
        if new_id in rekeyed:
            continue
        rekeyed[new_id] = item
    state["work_items"] = rekeyed
    if isinstance(state.get("issues"), dict):
        state["issues"] = state["work_items"]
    rekey_state_refs(state, rename)


__all__ = [
    "declared_version",
    "disambiguate_id",
    "fold_v4_scan_scalars",
    "migrate_v3_to_v4",
    "migrate_v4_to_v5",
    "migrate_v5_to_v6",
    "normalize_lang_scan_entry",
    "normalize_v5_scan_metadata",
    "pre_v4_id_rename_map",
    "reconcile_security_ids",
    "rekey_v3_id",
    "v3_id_rename_map",
]
