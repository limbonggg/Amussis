"""Security id re-key for the v3 -> v4 migration (identity contract §6).

Split out of :mod:`amussis.engine._state.id_migration` so both modules stay
under the 500-line convention; the facade keeps the public names. Bandit's
mint strips line-number prefixes from its code block through the shared
contract :mod:`amussis.engine.contracts.security_identity`, so the digest
here matches what the next scan mints. :func:`reconcile_security_id` repairs
ids already persisted under the pre-normalization scheme (see its docstring
for the exact boundary).
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Mapping
from typing import Any, cast

from amussis.base.repair import RepairReport
from amussis.engine._state.id_migration_base import rekey_state_refs
from amussis.engine._state.versioning import declared_or_legacy_version
from amussis.engine.contracts.issues import _occurrence_sort_key
from amussis.engine.contracts.security_identity import (
    identity_content,
    split_line_number,
)
from amussis.engine.contracts.state_types import StateModel

logger = logging.getLogger(__name__)

_DIGITS_RE = re.compile(r"^\d+$")
_LINE_OCCURRENCE_RE = re.compile(r"^(?:\d+)?#(\d+)$")
_BANDIT_TEST_ID_RE = re.compile(r"^B\d+$")


def _bandit_provenance(detail: dict[str, Any]) -> bool:
    """Whether a security record has positive evidence of coming from bandit.

    Bandit is the only security source whose stored content is a numbered
    code block. Generic entries hash the raw source line, so stripping their
    prefixes would re-key them onto an id the next scan never mints. Provenance
    is positive-evidence-only: a record naming a non-bandit source is not
    bandit (even when its ``test_name``/``kind`` looks bandit-shaped), and a
    record with no provenance at all is treated as non-bandit too.
    """
    source = detail.get("source")
    if source == "bandit":
        return True
    if source:
        return False
    for key in ("kind", "test_name"):
        value = detail.get(key)
        if isinstance(value, str) and _BANDIT_TEST_ID_RE.match(value):
            return True
    return False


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
    rest = parts[2:]
    if len(rest) < 3 or rest[0] != "security":
        return ""
    if len(rest) == 3:
        # Already v4: security::<f>::security::<check>::<digest>[#N].
        # Passing it through keeps a trailing occurrence suffix.
        return "::".join(parts)
    detail = item.get("detail") if isinstance(item, dict) else None
    record_detail = detail if isinstance(detail, dict) else {}
    content = record_detail.get("content")
    if not isinstance(content, str) or not content:
        return ""
    digest_source = content
    if _bandit_provenance(record_detail):
        line_number = _record_line(record_detail)
        if line_number is None or not _line_fully_stored(content, line_number):
            # Old records stored ``raw_code[:200]``: when the cut lands
            # inside the finding line, or the finding line is missing, the
            # full text is gone and no digest derived from the remainder
            # matches a fresh scan. Keep the old id rather than minting a
            # second wrong one.
            return ""
        digest_source = identity_content(content, line_number)
    digest = hashlib.sha256(digest_source[:200].encode("utf-8")).hexdigest()[:16]
    tail = rest[3:]
    occurrence = ""
    if tail and _DIGITS_RE.match(tail[0]):
        tail = tail[1:]
    if tail:
        match = _LINE_OCCURRENCE_RE.match(tail[0])
        if match is not None:
            occurrence = f"#{match.group(1)}"
            tail = tail[1:]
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


_DIGEST_RE = re.compile(r"^([0-9a-f]{16})(#\d+)?$")


def _record_line(detail: dict[str, Any]) -> int | None:
    raw = detail.get("line")
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else None


def _line_fully_stored(content: str, line: int) -> bool:
    """Whether *line*'s source text is complete and recognisable in *content*.

    Old records stored ``raw_code[:200]``: every line carries a number
    prefix. A normalized line can coincidentally start with its own line
    number, so a block whose only prefix is the finding's own is treated as
    ambiguous and left alone -- except a one-line block that ends with a
    newline: normalized content never keeps one, so the trailing newline
    marks a complete raw block unambiguously. A finding line that is the
    last line of a capped block may have lost its tail, and no digest
    derived from the remainder can match a fresh mint -- also left alone
    rather than writing a second wrong id.
    """
    lines = content.splitlines()
    capped = len(content) >= 200
    complete_tail = content.endswith(("\n", "\r"))
    numbered: list[tuple[int, int]] = []
    tolerated_tail = False
    unnumbered = False
    for index, raw in enumerate(lines):
        if not raw:
            continue
        parsed = split_line_number(raw)
        if parsed is None:
            # A capped block can end mid-prefix; tolerate only that last line.
            if capped and index == len(lines) - 1:
                tolerated_tail = True
                continue
            unnumbered = True
            continue
        numbered.append((parsed[0], index))
    if unnumbered and numbered:
        return False
    if not numbered and not capped:
        return True
    if (
        len(numbered) == 1
        and numbered[0][0] == line
        and not tolerated_tail
    ):
        return complete_tail
    if not any(number != line for number, _index in numbered):
        return False
    for number, index in numbered:
        if number == line:
            return (
                len(content) < 200
                or index < len(lines) - 1
                or complete_tail
            )
    return False


def _security_digests(content: object, line: int | None) -> tuple[str, str] | None:
    """``(raw-block digest, selected-line digest)`` for one stored block.

    ``None`` when the finding line cannot be recovered from the stored
    content, when both schemes agree (nothing to reconcile), or when the
    record is not a numbered block at all. The refusals live in
    :func:`_line_fully_stored`.
    """
    if not isinstance(content, str) or not content or line is None:
        return None
    if not _line_fully_stored(content, line):
        return None
    old_digest = hashlib.sha256(content[:200].encode("utf-8")).hexdigest()[:16]
    new_digest = hashlib.sha256(
        identity_content(content, line)[:200].encode("utf-8")
    ).hexdigest()[:16]
    if new_digest == old_digest:
        return None
    return old_digest, new_digest


def _security_id_pair(
    issue_id: str, item: dict[str, Any]
) -> tuple[str, str] | None:
    """``(old spelling, new spelling)`` for one record, or ``None``.

    Derived from the stored content whichever scheme the current id uses, so
    stale plan refs can be repaired even after the records were re-keyed.
    """
    parts = issue_id.split("::")
    if len(parts) < 5 or parts[0] != "security" or parts[2] != "security":
        return None
    match = _DIGEST_RE.match(parts[4])
    if match is None:
        return None
    detail = item.get("detail") if isinstance(item, dict) else None
    record_detail = detail if isinstance(detail, dict) else {}
    if "check_id" in record_detail:
        # C++ security-tools ids keep their dedupe token and are never
        # re-keyed from stored content.
        return None
    if not _bandit_provenance(record_detail):
        return None
    digests = _security_digests(
        record_detail.get("content"), _record_line(record_detail)
    )
    if digests is None:
        return None
    old_digest, new_digest = digests
    occurrence = match.group(2) or ""
    if match.group(1) == old_digest:
        return issue_id, "::".join(
            parts[:4] + [new_digest + occurrence] + parts[5:]
        )
    if match.group(1) == new_digest:
        return "::".join(
            parts[:4] + [old_digest + occurrence] + parts[5:]
        ), issue_id
    return None


def _undosed_legacy_spelling(
    issue_id: str,
    old_id: str,
    live_ids: Mapping[object, Any],
) -> str | None:
    """Legacy id of a dosed record without the dosing suffix, or ``None``.

    Dosing adds a ``#N`` suffix that the original legacy id never had. The
    phantom ``<old_digest>#N`` still heals an occurrence-suffixed ref, but a
    stale ref to the undosed legacy id needs the undosed spelling too. That
    reading is only proven when the base new-digest id is a different live
    record (the collision that caused the dosing) and the undosed legacy id
    is not itself live (then that record owns the spelling).
    """
    parts = issue_id.split("::")
    old_parts = old_id.split("::")
    if len(parts) < 5 or len(old_parts) < 5:
        return None
    current = _DIGEST_RE.match(parts[4])
    old = _DIGEST_RE.match(old_parts[4])
    if current is None or old is None:
        return None
    occurrence = current.group(2)
    if not occurrence or old.group(2) != occurrence:
        return None
    base_id = "::".join(parts[:4] + [current.group(1)] + parts[5:])
    if base_id == issue_id or base_id not in live_ids:
        return None
    undosed = "::".join(old_parts[:4] + [old.group(1)] + old_parts[5:])
    if undosed == old_id or undosed in live_ids:
        return None
    return undosed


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


def _security_id_alias_map(items: Mapping[object, Any]) -> dict[str, str]:
    """Alias map for stale refs before dosing live keys against collisions."""
    stable: set[str] = set()
    rename: dict[str, str] = {}
    stable_aliases: list[tuple[tuple[int, int], int, str, str]] = []
    phantoms: list[tuple[str, str]] = []
    pending: list[tuple[tuple[int, int], int, str, str]] = []
    for index, (current_id, item) in enumerate(items.items()):
        if not isinstance(current_id, str):
            continue
        record = item if isinstance(item, dict) else {}
        pair = _security_id_pair(current_id, record)
        if pair is None:
            stable.add(current_id)
        elif pair[1] == current_id:
            stable.add(current_id)
            stable_aliases.append(
                (_occurrence_sort_key(record), index, pair[0], current_id)
            )
            undosed = _undosed_legacy_spelling(current_id, pair[0], items)
            if undosed is not None:
                phantoms.append((undosed, current_id))
        else:
            pending.append((_occurrence_sort_key(record), index, *pair))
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
    for _position, _index, old_id, new_id in sorted(pending):
        candidate = new_id
        index = 2
        while candidate in taken:
            candidate = f"{new_id}#{index}"
            index += 1
        taken.add(candidate)
        rename[old_id] = candidate
    return rename


def _security_id_final_ids(
    items: Mapping[object, Any], rename: Mapping[str, str]
) -> dict[str, str]:
    """Resolve every live string key through *rename*, dosing collisions."""
    final: dict[str, str] = {}
    taken: set[str] = set()
    for old_id in items:
        if not isinstance(old_id, str):
            continue
        if old_id not in rename:
            final[old_id] = old_id
            taken.add(old_id)
    pending_old: list[tuple[tuple[int, int], int, str]] = [
        (
            _occurrence_sort_key(
                items[old_id] if isinstance(items[old_id], dict) else {}
            ),
            index,
            old_id,
        )
        for index, old_id in enumerate(items)
        if isinstance(old_id, str)
        and old_id in rename
        and old_id not in final
    ]
    for _position, _index, old_id in sorted(pending_old):
        candidate = rename[old_id]
        index = 2
        while candidate in taken:
            candidate = f"{rename[old_id]}#{index}"
            index += 1
        taken.add(candidate)
        final[old_id] = candidate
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
    rekeyed: dict[Any, Any] = {}
    changed = 0
    for old_id, item in items.items():
        new_id = final[old_id] if isinstance(old_id, str) else old_id
        if new_id != old_id:
            if isinstance(item, dict):
                item = dict(item)
                item["id"] = new_id
            changed += 1
            if (
                report is not None
                and isinstance(old_id, str)
                and isinstance(new_id, str)
            ):
                report.rekeyed[old_id] = new_id
        rekeyed[new_id] = item
    state["work_items"] = rekeyed
    if isinstance(state.get("issues"), dict):
        state["issues"] = state["work_items"]
    # A ref that names a live record follows that record's final id (a dosed
    # duplicate moves with its disposition); dead refs fall back to the raw
    # old->new map.
    resolved = {**rename, **final}
    changed_refs = rekey_state_refs(state, resolved)
    changed += len(changed_refs)
    if report is not None:
        for old_ref in changed_refs:
            new_ref = resolved.get(old_ref)
            if isinstance(new_ref, str):
                report.rekeyed.setdefault(old_ref, new_ref)
    plan = state.get("plan")
    if isinstance(plan, dict):
        from amussis.engine.plan_state import rewrite_plan_refs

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
