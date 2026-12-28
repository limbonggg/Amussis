"""Security id re-key for the v3 -> v4 migration (identity contract §6).

Split out of :mod:`amussis.engine._state.id_migration` so both modules stay
under the 500-line convention; the facade keeps the public names. Stored-content
recovery and legacy id pair derivation live in the sibling
:mod:`amussis.engine._state.id_migration_security_repair` and are re-exported
here where callers need them. Bandit's mint strips line-number prefixes from
its code block through the shared contract
:mod:`amussis.engine.contracts.security_identity`, so the digest here matches
what the next scan mints. :func:`reconcile_security_id` repairs ids already
persisted under the pre-normalization scheme (see its docstring for the exact
boundary).
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Mapping
from typing import Any, cast

from amussis.base.repair import RepairReport
from amussis.engine._state.id_migration_base import rekey_state_refs
from amussis.engine._state.id_migration_security_repair import (
    _bandit_provenance,
    _line_fully_stored,
    _record_line,
    _security_id_pair,
    _undosed_legacy_spelling,
)
from amussis.engine._state.versioning import declared_or_legacy_version
from amussis.engine.contracts.issues import _occurrence_sort_key
from amussis.engine.contracts.security_identity import identity_content
from amussis.engine.contracts.state_types import StateModel

logger = logging.getLogger(__name__)

_DIGITS_RE = re.compile(r"^\d+$")
_LINE_OCCURRENCE_RE = re.compile(r"^(?:\d+)?#(\d+)$")


def _security_rekey_rest(parts: list[str]) -> list[str] | None:
    """The v3 payload segments of a security id, or ``None`` if malformed."""
    rest = parts[2:]
    if len(rest) < 3 or rest[0] != "security":
        return None
    return rest


def _security_record_content(
    item: dict[str, Any],
) -> tuple[dict[str, Any], str] | None:
    """The record's ``detail`` mapping and non-empty stored content, if any."""
    detail = item.get("detail") if isinstance(item, dict) else None
    record_detail = detail if isinstance(detail, dict) else {}
    content = record_detail.get("content")
    if not isinstance(content, str) or not content:
        return None
    return record_detail, content


def _security_digest_source(
    record_detail: dict[str, Any], content: str
) -> str | None:
    """Text to digest for one security id, or ``None`` when unrecoverable.

    Non-bandit records digest their raw stored content, matching their mint;
    bandit records digest ``identity_content`` of the finding line and are
    refused when that line is not fully recoverable from the stored block.
    """
    if not _bandit_provenance(record_detail):
        return content
    line_number = _record_line(record_detail)
    if line_number is None or not _line_fully_stored(content, line_number):
        # Old records stored ``raw_code[:200]``: when the cut lands inside the
        # finding line, or the finding line is missing, the full text is gone
        # and no digest derived from the remainder matches a fresh scan. Keep
        # the old id rather than minting a second wrong one.
        return None
    return identity_content(content, line_number)


def _security_occurrence_tail(rest: list[str]) -> tuple[list[str], str]:
    """Split the legacy line number and occurrence suffix off an id payload.

    Returns the remaining tail (preserved verbatim after the digest) and the
    ``#<n>`` occurrence suffix folded into the digest, or ``""`` if absent.
    """
    tail = rest[3:]
    occurrence = ""
    if tail and _DIGITS_RE.match(tail[0]):
        tail = tail[1:]
    if tail:
        match = _LINE_OCCURRENCE_RE.match(tail[0])
        if match is not None:
            occurrence = f"#{match.group(1)}"
            tail = tail[1:]
    return tail, occurrence


def _security_rekey(parts: list[str], item: dict[str, Any]) -> str:
    """Re-key one v3 double-path security id from its stored content.

    ``security::<f>::security::<check>::<f>::<line>[::<i>-<slug>]`` becomes
    ``security::<f>::security::<check>::<sha256(normalized content)[:16]>``,
    where the normalization strips bandit's line-number prefixes so a shifted
    code block keeps its identity; non-bandit records keep the raw content
    digest their mint uses. An occurrence slug is preserved verbatim, and a
    ``<line>#<n>`` suffix folds into the digest as ``#<n>`` (the shape the
    mint emits for repeated identical findings). A record without stored
    content keeps its old id: it cannot be re-keyed, resolves by absence on
    the next scan, and the suspect guard still governs that resolution.
    """
    rest = _security_rekey_rest(parts)
    if rest is None:
        return ""
    if len(rest) == 3:
        # Already v4: security::<f>::security::<check>::<digest>[#N].
        # Passing it through keeps a trailing occurrence suffix.
        return "::".join(parts)
    payload = _security_record_content(item)
    if payload is None:
        return ""
    record_detail, content = payload
    digest_source = _security_digest_source(record_detail, content)
    if digest_source is None:
        return ""
    digest = hashlib.sha256(digest_source[:200].encode("utf-8")).hexdigest()[:16]
    tail, occurrence = _security_occurrence_tail(rest)
    head = [parts[0], parts[1], "security", rest[1], digest + occurrence]
    return "::".join(head + tail) if tail else "::".join(head)


def _cxx_security_rekey(parts: list[str]) -> str:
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


def rekey_security_id(parts: list[str], item: dict[str, Any]) -> str:
    """Re-key one double-path security id, or "" when it keeps no identity.

    C++ security-tools records carry ``detail.check_id`` and keep their
    dedupe token; generic/bandit records digest stored content.
    """
    detail = item.get("detail") if isinstance(item, dict) else None
    if isinstance(detail, dict) and "check_id" in detail:
        return _cxx_security_rekey(parts)
    return _security_rekey(parts, item)


def reconcile_security_id(issue_id: str, item: dict[str, Any]) -> str:
    """Re-key one already-v4 security id minted from the raw numbered block.

    Before identity selected the finding line, bandit minted
    ``sha256(detail.content[:200])[:16]``: the digest of the whole numbered
    block, so any unrelated insertion above the finding moved it. When the
    stored digest is exactly that old value and the finding line is fully
    recoverable from the stored content, return the id a fresh scan mints
    under the current scheme. Everything else is returned unchanged.

    Migrated: numbered-block ids whose finding line survived the old 200-char
    storage cut. Not migrated (the bytes are gone; a re-key would only guess):
    ids whose line was cut or absent from the stored block, generic security
    records (their digest never normalized), and C++ security-tools ids. A
    stored line that itself begins with its own line number is also left
    alone: it is indistinguishable from a numbered block, so re-normalizing
    it would strip real source text.
    """
    pair = _security_id_pair(issue_id, item)
    if pair is None or pair[0] != issue_id:
        return issue_id
    return pair[1]


def _record_stable_security_transition(
    current_id: str,
    old_id: str,
    record: dict[str, Any],
    items: Mapping[object, Any],
    *,
    index: int,
    stable_aliases: list[tuple[tuple[int, int], int, str, str]],
    phantoms: list[tuple[str, str]],
) -> None:
    stable_aliases.append((_occurrence_sort_key(record), index, old_id, current_id))
    undosed = _undosed_legacy_spelling(current_id, old_id, items)
    if undosed is not None:
        phantoms.append((undosed, current_id))


def _record_security_transition(
    current_id: str,
    item: Any,
    items: Mapping[object, Any],
    *,
    index: int,
    stable: set[str],
    stable_aliases: list[tuple[tuple[int, int], int, str, str]],
    phantoms: list[tuple[str, str]],
    pending: list[tuple[tuple[int, int], int, str, str]],
) -> None:
    record = item if isinstance(item, dict) else {}
    pair = _security_id_pair(current_id, record)
    if pair is None:
        stable.add(current_id)
    elif pair[1] == current_id:
        stable.add(current_id)
        _record_stable_security_transition(
            current_id,
            pair[0],
            record,
            items,
            index=index,
            stable_aliases=stable_aliases,
            phantoms=phantoms,
        )
    else:
        pending.append((_occurrence_sort_key(record), index, *pair))


def _collect_security_transitions(
    items: Mapping[object, Any],
) -> tuple[
    set[str],
    list[tuple[tuple[int, int], int, str, str]],
    list[tuple[str, str]],
    list[tuple[tuple[int, int], int, str, str]],
]:
    stable: set[str] = set()
    stable_aliases: list[tuple[tuple[int, int], int, str, str]] = []
    phantoms: list[tuple[str, str]] = []
    pending: list[tuple[tuple[int, int], int, str, str]] = []
    for index, (current_id, item) in enumerate(items.items()):
        if not isinstance(current_id, str):
            continue
        _record_security_transition(
            current_id,
            item,
            items,
            index=index,
            stable=stable,
            stable_aliases=stable_aliases,
            phantoms=phantoms,
            pending=pending,
        )
    return stable, stable_aliases, phantoms, pending


def _unique_security_candidate(new_id: str, taken: set[str]) -> str:
    candidate = new_id
    suffix = 2
    while candidate in taken:
        candidate = f"{new_id}#{suffix}"
        suffix += 1
    return candidate


def _dose_pending_security_aliases(
    pending: list[tuple[tuple[int, int], int, str, str]],
    taken: set[str],
    rename: dict[str, str],
) -> None:
    for _position, _index, old_id, new_id in sorted(pending):
        candidate = _unique_security_candidate(new_id, taken)
        taken.add(candidate)
        rename[old_id] = candidate


def _security_id_alias_map(items: Mapping[object, Any]) -> dict[str, str]:
    """Alias map for stale refs before dosing live keys against collisions."""
    stable, stable_aliases, phantoms, pending = _collect_security_transitions(items)
    rename: dict[str, str] = {}
    # Two stable records can share one legacy block digest when they point at
    # different source lines. Pick the earliest occurrence deterministically,
    # independent of persisted map order; its undosed spelling remains only a
    # fallback alias so a live pending record can still dose beside it.
    for _position, _index, old_id, new_id in sorted(stable_aliases):
        rename.setdefault(old_id, new_id)
    for old_id, new_id in phantoms:
        rename.setdefault(old_id, new_id)
    taken = set(stable)
    # The fresh mint suffixes occurrences in (line, col) order; dose in the
    # same order so migrated ids match the next scan even when the persisted
    # map was written in a different order.
    _dose_pending_security_aliases(pending, taken, rename)
    return rename


def _collect_pending_final_ids(
    items: Mapping[object, Any], rename: Mapping[str, str]
) -> list[tuple[tuple[int, int], int, str]]:
    pending: list[tuple[tuple[int, int], int, str]] = []
    for index, old_id in enumerate(items):
        if not isinstance(old_id, str) or old_id not in rename:
            continue
        item = items[old_id]
        record = item if isinstance(item, dict) else {}
        pending.append((_occurrence_sort_key(record), index, old_id))
    return pending


def _seed_final_ids(
    items: Mapping[object, Any], rename: Mapping[str, str]
) -> tuple[dict[str, str], set[str]]:
    final: dict[str, str] = {}
    taken: set[str] = set()
    for old_id in items:
        if isinstance(old_id, str) and old_id not in rename:
            final[old_id] = old_id
            taken.add(old_id)
    return final, taken


def _dose_pending_final_ids(
    pending: list[tuple[tuple[int, int], int, str]],
    rename: Mapping[str, str],
    final: dict[str, str],
    taken: set[str],
) -> None:
    for _position, _index, old_id in sorted(pending):
        candidate = _unique_security_candidate(rename[old_id], taken)
        taken.add(candidate)
        final[old_id] = candidate


def _security_id_final_ids(
    items: Mapping[object, Any], rename: Mapping[str, str]
) -> dict[str, str]:
    """Resolve every live string key through *rename*, dosing collisions."""
    final, taken = _seed_final_ids(items, rename)
    pending = _collect_pending_final_ids(items, rename)
    _dose_pending_final_ids(pending, rename, final, taken)
    return final


def security_id_rename_map(items: Mapping[object, Any]) -> dict[str, str]:
    """Exact old->new map for bandit records whose stored block is recoverable.

    The pair is derived from stored content on every load, not only while an
    id is still old: a plan verb can re-save stale refs over an already
    normalized document, and the next load must still repair them. Records
    already at their stable spelling keep it; only records still carrying the
    old spelling are dosed on collision, so a stable record is never moved off
    its id (``#2`` order mirrors the occurrence pass). The result is the same
    resolved map ``reconcile_security_ids`` applies to live keys and refs.
    """
    rename = _security_id_alias_map(items)
    resolved = {**rename, **_security_id_final_ids(items, rename)}
    return {
        old_id: new_id
        for old_id, new_id in resolved.items()
        if old_id != new_id
    }


def _record_security_rekey(
    report: RepairReport | None, old_id: object, new_id: object
) -> None:
    """Record one work-item rekey in *report* when both ids are strings."""
    if (
        report is not None
        and isinstance(old_id, str)
        and isinstance(new_id, str)
    ):
        report.rekeyed[old_id] = new_id


def _rekey_security_work_items(
    state: dict[str, Any],
    items: Mapping[object, Any],
    final: Mapping[str, str],
    report: RepairReport | None,
) -> int:
    """Rebuild and install work items under their final ids."""
    rekeyed: dict[Any, Any] = {}
    changed = 0
    for old_id, item in items.items():
        new_id = final[old_id] if isinstance(old_id, str) else old_id
        if new_id != old_id:
            if isinstance(item, dict):
                item = dict(item)
                item["id"] = new_id
            changed += 1
            _record_security_rekey(report, old_id, new_id)
        rekeyed[new_id] = item
    state["work_items"] = rekeyed
    if isinstance(state.get("issues"), dict):
        state["issues"] = state["work_items"]
    return changed


def _rekey_security_state_refs(
    state: dict[str, Any],
    resolved: dict[str, str],
    report: RepairReport | None,
) -> int:
    """Rewrite state-side references through *resolved* and record them."""
    changed_refs = rekey_state_refs(state, resolved)
    if report is not None:
        for old_ref in changed_refs:
            new_ref = resolved.get(old_ref)
            if isinstance(new_ref, str):
                report.rekeyed.setdefault(old_ref, new_ref)
    return len(changed_refs)


def _rekey_security_plan_refs(
    plan: dict[str, Any],
    resolved: Mapping[str, str],
    report: RepairReport | None,
) -> int:
    """Rewrite plan-side references through *resolved*; return changes count."""
    from amussis.engine.plan_state import rewrite_plan_refs

    changed = 0

    def tracked(value: str) -> str:
        nonlocal changed
        new = resolved.get(value)
        if new is None or new == value:
            return value
        changed += 1
        if report is not None:
            report.rekeyed.setdefault(value, new)
        return new

    rewrite_plan_refs(plan, tracked)
    return changed


def reconcile_security_ids(
    state: StateModel | dict[str, Any],
    report: RepairReport | None = None,
) -> None:
    """Re-key already-v4 security ids minted before bandit's line selection.

    The v3->v4 ladder only runs on pre-v4 documents, so a v7 document still
    carrying a digest of the raw numbered block is never revisited and the
    next scan orphans it as scan-absent, losing its dispositions. This
    load-time pass derives the old->new map from stored content (even when
    the records are already normalized, so stale plan refs from a plan-only
    verb re-save are healed) and rewrites the records plus every live
    reference, state-side and plan-side.

    It runs during load normalization rather than as a version-ladder step:
    the ladder pins strictly advancing versions, and a legacy plan folded in
    after the ladder must be rewritten with the same map too.
    """
    if declared_or_legacy_version(state) < 4:
        return
    # Both union arms are dicts at runtime (StateModel is a TypedDict); the
    # cast only bridges mypy's refusal to treat a TypedDict as a mutable
    # mapping of arbitrary keys, which the legacy "issues" alias needs.
    state = cast(dict[str, Any], state)
    items = state.get("work_items")
    if not isinstance(items, dict):
        return
    rename = _security_id_alias_map(items)
    if not rename:
        return
    final = _security_id_final_ids(items, rename)
    changed = _rekey_security_work_items(state, items, final, report)
    # A ref that names a live record follows that record's final id (a dosed
    # duplicate moves with its disposition); dead refs fall back to the raw
    # old->new map.
    resolved = {**rename, **final}
    changed += _rekey_security_state_refs(state, resolved, report)
    plan = state.get("plan")
    if isinstance(plan, dict):
        changed += _rekey_security_plan_refs(plan, resolved, report)
    if changed:
        logger.warning(
            "Re-keyed %d security reference(s) persisted under the "
            "pre-normalization bandit scheme", changed,
        )


__all__ = [
    "reconcile_security_id",
    "reconcile_security_ids",
    "rekey_security_id",
    "security_id_rename_map",
]
