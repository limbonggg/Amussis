"""State v3 -> v4 id re-key (identity contract §6).

Extracted from ``schema.py`` so the grandfathered ladder module does
not grow; ``schema.py`` owns the ladder.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from typing import Any

from amussis.base.coercions import coerce_number
from amussis.engine._state.potential_migration import migrate_v5_to_v6
from amussis.engine._state.versioning import declared_or_legacy_version
from amussis.engine.contracts.state_types import SCAN_METADATA_RESERVED_KEYS
from amussis.engine.state_lang import resolve_state_lang


_DIGITS_RE = re.compile(r"^\d+$")
_OCCURRENCE_RE = re.compile(r"^#\d+$")
_KTLINT_COORD_RE = re.compile(r"^\d+:\d+$")


def _security_rekey(parts: list[str], item: dict[str, Any]) -> str:
    """Re-key one v3 double-path security id from its stored content.

    ``security::<f>::security::<check>::<f>::<line>[::<i>-<slug>]`` becomes
    ``security::<f>::security::<check>::<sha256(content[:200])[:16]>`` with
    any occurrence slug preserved verbatim. A record without stored content
    keeps its old id: it cannot be re-keyed, resolves by absence on the
    next scan, and the suspect guard still governs that resolution.
    """
    rest = parts[2:]
    if len(rest) < 3 or rest[0] != "security":
        return ""
    detail = item.get("detail") if isinstance(item, dict) else None
    content = detail.get("content") if isinstance(detail, dict) else None
    if not isinstance(content, str) or not content:
        return ""
    digest = hashlib.sha256(
        content[:200].encode("utf-8")).hexdigest()[:16]
    tail = rest[3:]
    if tail and _DIGITS_RE.match(tail[0]):
        tail = tail[1:]
    head = [parts[0], parts[1], "security", rest[1], digest]
    return "::".join(head + tail) if tail else "::".join(head)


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


def _cxx_security_rekey(parts: list[str], item: dict[str, Any]) -> str:
    """Re-key one C++ security-tools id, keeping its dedupe token.

    ``security::<f>::security::<kind>::<rel>::<line>::<token>`` becomes
    ``security::<f>::security::<kind>::<token>`` — the token is the content
    key (minted sibling shape), never a digest of ``detail.content``.
    Discriminator: the C++ detail carries a ``check_id`` key; the generic
    Python security detail does not (bandit carries ``source`` but no
    ``check_id`` and follows the digest rule). The 5-segment form is
    already v4 and passes through unchanged (idempotency).
    """
    if len(parts) == 5:
        return "::".join(parts)
    if len(parts) >= 6:
        return "::".join([parts[0], parts[1], "security", parts[3], parts[-1]])
    return ""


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
    if len(parts) < 2:
        return issue_id
    record = item if isinstance(item, dict) else {}
    if parts[0] == "security" and len(parts) >= 3 and parts[2] == "security":
        # C++ security-tools records carry detail.check_id and keep their
        # dedupe token; generic/bandit records digest stored content.
        if "check_id" in _detail_of(record):
            return _cxx_security_rekey(parts, record) or issue_id
        rebuilt = _security_rekey(parts, record)
        return rebuilt or issue_id
    name = "::".join(parts[2:])
    if not name:
        return issue_id
    segments = name.split("::")
    last = segments[-1]
    if segments[0] == "cohesion" and len(segments) == 2:
        return "::".join(parts[:2] + ["cohesion"])
    if segments[0] == "unused_import" and len(segments) >= 2 \
            and _DIGITS_RE.match(segments[1]):
        if len(segments) == 2:
            return "::".join(parts[:2] + ["unused_import"])
        return "::".join(parts[:2] + ["unused_import"] + segments[2:])
    if segments[0] in ("empty_catch", "unreachable_code") \
            and len(segments) == 2 and _DIGITS_RE.match(segments[1]):
        return "::".join(parts[:2] + [segments[0]])
    if segments[0] == "ktlint_violation" and len(segments) >= 3 \
            and _KTLINT_COORD_RE.match(segments[-1]):
        # Real ktlint parser detail is {rule, column} only — the message
        # survives on the record summary (tool phase sets summary=message).
        # Use detail.message when present, else the stored summary.
        detail = _detail_of(record)
        message = detail.get("message")
        if not (isinstance(message, str) and message):
            summary = record.get("summary") if isinstance(record, dict) else None
            message = summary if isinstance(summary, str) and summary else None
        if message:
            digest = hashlib.sha1(message.encode("utf-8")).hexdigest()[:8]
            kept = segments[:-1] + [digest]
            return "::".join(parts[:2] + kept)
        return "::".join(parts[:2] + segments[:-1])
    if _OCCURRENCE_RE.match(last):
        head = "::".join(parts[:2] + segments[:-1])
        return _strip_trailing_line(head) + "::" + last if segments[:-1] else issue_id
    # tool smells ``{smell}::{line}::{col}?::{sha1(msg)[:8]}?``: the trailing
    # digest (when present) is already the content key — drop the numeric
    # line/col segments ahead of it, keep everything else.
    if len(segments) >= 3 and _DIGITS_RE.match(segments[-2]) \
            and not _DIGITS_RE.match(segments[-1]) \
            and not _KTLINT_COORD_RE.match(segments[-1]):
        # Covers tool smells ({smell}::{line}::[{col}::]{digest}) and the
        # 3-segment cppcheck form ({smell}::{line}::{md5[:8]}): the trailing
        # digest already IS the content key — drop the numeric segments.
        trimmed = segments[:-1]
        while len(trimmed) >= 2 and _DIGITS_RE.match(trimmed[-1]):
            trimmed = trimmed[:-1]
        return "::".join(parts[:2] + trimmed + [segments[-1]])
    return "::".join(parts[:2] + [_strip_trailing_line(name)])


def _rekey_state_refs(state: dict[str, Any], rename: dict[str, str]) -> None:
    """Rewrite state-side id references through a computed rename map."""
    dismissals = state.get("concern_dismissals")
    if isinstance(dismissals, dict):
        for entry in dismissals.values():
            if isinstance(entry, dict):
                sources = entry.get("source_issue_ids")
                if isinstance(sources, list):
                    entry["source_issue_ids"] = [
                        rename.get(s, s) if isinstance(s, str) else s
                        for s in sources]
    items = state.get("work_items")
    if not isinstance(items, dict):
        return
    for item in items.values():
        if not isinstance(item, dict):
            continue
        detail = item.get("detail")
        if isinstance(detail, dict):
            merged = detail.get("merged_from")
            if isinstance(merged, list):
                detail["merged_from"] = [
                    rename.get(m, m) if isinstance(m, str) else m
                    for m in merged]
        attestation = item.get("resolution_attestation")
        if isinstance(attestation, dict):
            into = attestation.get("merged_into")
            if isinstance(into, str) and into in rename:
                attestation["merged_into"] = rename[into]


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
        # Disambiguate every id, fixed points included: a re-keyed id can
        # land on a spelling another record still owns unchanged, and
        # skipping the check for fixed points made the map non-injective
        # (the migration then dropped the second record).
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
    _rekey_state_refs(state, rename)


_SCAN_ENTRY_FIELDS = (
    "scan_path",
    "last_scan",
    "scan_count",
    "deferred_scans_since_boundary",
    "last_deferred_scan",
    "scan_profile",
    "profile",
    "declared_detectors",
)


def _entry_text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _entry_count(value: object) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return max(0, value)
    number = coerce_number(value)
    return max(0, int(number)) if number is not None else 0


def normalize_lang_scan_entry(raw: object) -> dict[str, Any]:
    """Coerce one per-language scan-metadata mapping to the v5 entry shape."""
    source = raw if isinstance(raw, dict) else {}
    entry: dict[str, Any] = {
        "scan_path": _entry_text(source.get("scan_path")),
        "last_scan": _entry_text(source.get("last_scan")),
        "scan_count": _entry_count(source.get("scan_count")),
        "deferred_scans_since_boundary": _entry_count(
            source.get("deferred_scans_since_boundary")
        ),
        "last_deferred_scan": _entry_text(source.get("last_deferred_scan")),
    }
    # The scan profile is presentation state recorded by boundary scans.
    # Preserve a readable value under either spelling; absent or unreadable
    # stays absent so legacy entries keep their exact shape.
    scan_profile = _entry_text(source.get("scan_profile")) or _entry_text(
        source.get("profile")
    )
    if scan_profile is not None and scan_profile.strip().lower() in {
        "objective",
        "full",
        "ci",
    }:
        entry["scan_profile" if "scan_profile" in source else "profile"] = (
            scan_profile.strip().lower()
        )
    # Declared detectors: present lists normalize sorted-unique; an absent
    # key stays absent (no coverage denominator may be fabricated).
    raw_declared = source.get("declared_detectors")
    if isinstance(raw_declared, (list, tuple, set, frozenset)):
        entry["declared_detectors"] = sorted(
            {
                item.strip()
                for item in raw_declared
                if isinstance(item, str) and item.strip()
            }
        )
    return entry


def _entry_is_default(entry: dict[str, Any]) -> bool:
    return entry == {
        "scan_path": None,
        "last_scan": None,
        "scan_count": 0,
        "deferred_scans_since_boundary": 0,
        "last_deferred_scan": None,
    }


def fold_v4_scan_scalars(state: dict[str, Any]) -> None:
    """Fold v4 scalar scan fields into ``scan_metadata[lang]`` in place.

    The v4 document carried the scan fields at the top level; v5 keys them
    per language (the document's own language, then ``"unknown"``).
    Idempotent: a v5 document passes through unchanged and an all-default
    fold creates no entry.
    """
    metadata = state.get("scan_metadata")
    has_scalars = any(
        key in state for key in ("last_scan", "scan_count", "scan_path")
    ) or (
        isinstance(metadata, dict)
        and ("last_deferred_scan" in metadata or "deferred_scans_since_boundary" in metadata)
    )
    if not has_scalars:
        return
    working: dict[str, Any] = metadata if isinstance(metadata, dict) else {}
    missing = object()
    raw_scalars = {
        "scan_path": state.pop("scan_path", missing),
        "last_scan": state.pop("last_scan", missing),
        "scan_count": state.pop("scan_count", missing),
        "deferred_scans_since_boundary": working.pop(
            "deferred_scans_since_boundary", missing
        ),
        "last_deferred_scan": working.pop("last_deferred_scan", missing),
    }
    # A present top-level key is the old writer's latest word for that field
    # (even when it carries the default); an absent key only fills gaps.
    present_fields = {
        name for name, value in raw_scalars.items() if value is not missing
    }
    scalars = {
        name: (None if value is missing else value)
        for name, value in raw_scalars.items()
    }
    stamped = state.get("lang")
    lang = (
        resolve_state_lang(state)
        or (stamped.strip().lower() if isinstance(stamped, str) and stamped.strip() else None)
        or "unknown"
    )
    if lang in SCAN_METADATA_RESERVED_KEYS:
        lang = "unknown"
    folded = normalize_lang_scan_entry(scalars)
    existing = working.get(lang)
    if isinstance(existing, dict):
        entry = normalize_lang_scan_entry(existing)
        for field_name in _SCAN_ENTRY_FIELDS:
            if field_name in present_fields:
                if field_name in folded:
                    entry[field_name] = folded[field_name]
                else:
                    entry.pop(field_name, None)
            elif field_name not in existing and field_name in folded:
                entry[field_name] = folded[field_name]
    else:
        entry = folded
        if _entry_is_default(entry):
            state["scan_metadata"] = working
            return
    working[lang] = entry
    state["scan_metadata"] = working


def validate_lang_scan_entries(metadata: object) -> None:
    """Refuse malformed per-language scan entries (post-normalize shape).

    Loaders normalize before validating, but ``save_state`` validates a
    mutator's in-memory document directly — a negative count or a
    non-normalized language key set there must fail the write, not drift
    into the file. Reserved (project-level) keys are not entries.
    """
    if not isinstance(metadata, dict):
        return
    for key, entry in metadata.items():
        if key in SCAN_METADATA_RESERVED_KEYS or not isinstance(entry, dict):
            continue
        if not isinstance(key, str) or not key.strip() or key != key.strip().lower():
            raise ValueError(f"state.scan_metadata language key {key!r} is not normalized")
        for field_name in ("scan_count", "deferred_scans_since_boundary"):
            if field_name in entry:
                value = entry[field_name]
                if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                    raise ValueError(
                        f"state.scan_metadata[{key}].{field_name} must be a non-negative int"
                    )
        for field_name in (
            "scan_path",
            "last_scan",
            "last_deferred_scan",
            "scan_profile",
            "profile",
        ):
            if field_name in entry and entry[field_name] is not None and not isinstance(entry[field_name], str):
                raise ValueError(f"state.scan_metadata[{key}].{field_name} must be a string or null")
        if "declared_detectors" in entry:
            declared = entry["declared_detectors"]
            if not isinstance(declared, list) or not all(
                isinstance(item, str) for item in declared
            ):
                raise ValueError(f"state.scan_metadata[{key}].declared_detectors must be a list of strings")


def normalize_v5_scan_metadata(state: dict[str, Any]) -> None:
    """Fold v4 scalars, then normalize every per-language entry in place."""
    fold_v4_scan_scalars(state)
    metadata = state.get("scan_metadata")
    if not isinstance(metadata, dict):
        return
    for key in list(metadata):
        if key not in SCAN_METADATA_RESERVED_KEYS and isinstance(metadata[key], dict):
            metadata[key] = normalize_lang_scan_entry(metadata[key])


def migrate_v4_to_v5(state: dict[str, Any]) -> None:
    """Reshape a v4 document to v5: scalar scan fields become per-language.

    Records, history rows, and scores are untouched — only the scan ledger
    moves. The version stamp itself is the ladder's job.
    """
    fold_v4_scan_scalars(state)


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
    "rekey_v3_id",
    "v3_id_rename_map",
]
