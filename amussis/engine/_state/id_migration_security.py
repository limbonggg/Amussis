"""Security id re-key for the v3 -> v4 migration (identity contract §6).

Split out of :mod:`amussis.engine._state.id_migration` so both modules stay
under the 500-line convention; the facade keeps the public names. Bandit's
mint (``bandit_adapter``) strips line-number prefixes from its code block, so
the digest here must do the same or a migrated record orphans against the
next scan. :func:`reconcile_security_id` repairs ids already persisted under
the pre-normalization scheme (see its docstring for the exact boundary).
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Mapping
from typing import Any, cast

from amussis.engine._state.id_migration_base import rekey_state_refs
from amussis.engine._state.versioning import declared_or_legacy_version
from amussis.engine.contracts.issues import _occurrence_sort_key
from amussis.engine.contracts.state_types import StateModel

logger = logging.getLogger(__name__)

_DIGITS_RE = re.compile(r"^\d+$")
_LINE_OCCURRENCE_RE = re.compile(r"^(?:\d+)?#(\d+)$")
_LINE_NUMBER_PREFIX_RE = re.compile(r"^(\d+)[ \t]")
_BANDIT_TEST_ID_RE = re.compile(r"^B\d+$")


def _line_text(text: str, line: int) -> str | None:
    """Return *text*'s line numbered *line*, with its prefix removed."""
    for raw in text.splitlines():
        match = _LINE_NUMBER_PREFIX_RE.match(raw)
        if match is not None and int(match.group(1)) == line:
            return raw[match.end():]
    return None


def _identity_content(content: str, line: int | None = None) -> str:
    """Strip bandit's ``<line-number> `` prefixes from one code block.

    ``bandit_adapter.identity_content`` applies the same rule when minting
    ids; the two must stay in lockstep or a migrated record orphans against
    the next scan. When *line* is known and appears in the block, only that
    line's text is kept; otherwise every prefix is stripped. Truncation to
    the stored 200-char budget happens AFTER this selection, never before.
    """
    if line is not None:
        selected = _line_text(content, line)
        if selected is not None:
            return selected
    return "\n".join(
        _LINE_NUMBER_PREFIX_RE.sub("", one, count=1)
        for one in content.splitlines()
    )


def _bandit_provenance(detail: dict[str, Any]) -> bool | None:
    """Whether a security record came from bandit: True/False, None if unstated.

    Bandit is the only security source whose stored content is a numbered
    code block. Generic entries (``make_security_entry``) hash the raw source
    line, so stripping their prefixes would re-key them onto an id the next
    scan never mints. A record carrying no provenance at all is normalized
    (pre-provenance bandit state); a record that names a non-bandit source is
    not.
    """
    if detail.get("source") == "bandit":
        return True
    if detail.get("test_name"):
        return True
    kind = detail.get("kind")
    if isinstance(kind, str) and kind:
        return _BANDIT_TEST_ID_RE.match(kind) is not None
    return None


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
    if _bandit_provenance(record_detail) is not False:
        raw_line = record_detail.get("line")
        line_number = (
            raw_line
            if isinstance(raw_line, int) and not isinstance(raw_line, bool)
            else None
        )
        if len(content) >= 200 and (
            line_number is None
            or not _line_fully_stored(content, line_number)
        ):
            # Old records stored ``raw_code[:200]``: when the cut lands
            # inside the finding line, the full text is gone and no digest
            # derived from the remainder matches a fresh scan. Keep the old
            # id rather than minting a second wrong one.
            return ""
        digest_source = _identity_content(content, line_number)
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


def rekey_security_id(parts: list[str], item: dict[str, Any]) -> str:
    """Re-key one double-path security id, or "" when it keeps no identity.

    C++ security-tools records carry ``detail.check_id`` and keep their
    dedupe token; generic/bandit records digest stored content.
    """
    detail = item.get("detail") if isinstance(item, dict) else None
    if isinstance(detail, dict) and "check_id" in detail:
        return _cxx_security_rekey(parts, item)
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
    ambiguous and left alone. A finding line that is the last line of a
    capped block may have lost its tail, and no digest derived from the
    remainder can match a fresh mint -- also left alone rather than writing
    a second wrong id.
    """
    lines = content.splitlines()
    capped = len(content) >= 200
    complete_tail = content.endswith(("\n", "\r"))
    numbered: list[tuple[int, int]] = []
    for index, raw in enumerate(lines):
        if not raw:
            continue
        match = _LINE_NUMBER_PREFIX_RE.match(raw)
        if match is None:
            # A capped block can end mid-prefix; tolerate only that last line.
            if capped and index == len(lines) - 1:
                continue
            return False
        numbered.append((int(match.group(1)), index))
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
        _identity_content(content, line)[:200].encode("utf-8")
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
    if _bandit_provenance(record_detail) is False:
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


def security_id_rename_map(items: Mapping[object, Any]) -> dict[str, str]:
    """Exact old->new map for bandit records whose stored block is recoverable.

    The pair is derived from stored content on every load, not only while an
    id is still old: a plan verb can re-save stale refs over an already
    normalized document, and the next load must still repair them. Records
    already at their stable spelling keep it; only records still carrying the
    old spelling are dosed on collision, so a stable record is never moved off
    its id (``#2`` order mirrors the occurrence pass).
    """
    stable: set[str] = set()
    already: list[tuple[str, str]] = []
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
            already.append(pair)
        else:
            pending.append((_occurrence_sort_key(record), index, *pair))
    rename: dict[str, str] = {}
    for old_id, new_id in already:
        rename[old_id] = new_id
    taken = set(stable)
    # The fresh mint suffixes occurrences in (line, col) order; dose in the
    # same order so migrated ids match the next scan even when the persisted
    # map was written in a different order.
    for _position, _index, old_id, new_id in sorted(pending):
        if old_id in rename:
            continue
        candidate = new_id
        index = 2
        while candidate in taken:
            candidate = f"{new_id}#{index}"
            index += 1
        taken.add(candidate)
        rename[old_id] = candidate
    return rename


def reconcile_security_ids(state: StateModel | dict[str, Any]) -> None:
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
    rename = security_id_rename_map(items)
    if not rename:
        return
    # Live ids keep their spelling; a record still carrying an old spelling
    # is dosed rather than overwriting the stable record it collides with.
    final: dict[Any, str] = {}
    taken: set[Any] = set()
    for old_id in items:
        if not isinstance(old_id, str) or old_id not in rename:
            final[old_id] = old_id
            taken.add(old_id)
    pending_old = [
        (
            _occurrence_sort_key(
                items[old_id] if isinstance(items[old_id], dict) else {}
            ),
            index,
            old_id,
        )
        for index, old_id in enumerate(items)
        if old_id not in final
    ]
    for _position, _index, old_id in sorted(pending_old):
        candidate = rename[old_id]
        index = 2
        while candidate in taken:
            candidate = f"{rename[old_id]}#{index}"
            index += 1
        taken.add(candidate)
        final[old_id] = candidate
    rekeyed: dict[str, Any] = {}
    changed = 0
    for old_id, item in items.items():
        new_id = final[old_id]
        if new_id != old_id and isinstance(item, dict):
            item = dict(item)
            item["id"] = new_id
            changed += 1
        rekeyed[new_id] = item
    state["work_items"] = rekeyed
    if isinstance(state.get("issues"), dict):
        state["issues"] = state["work_items"]
    # A ref that names a live record follows that record's final id (a dosed
    # duplicate moves with its disposition); dead refs fall back to the raw
    # old->new map.
    resolved = {**rename, **final}
    rekey_state_refs(state, resolved)
    plan = state.get("plan")
    if isinstance(plan, dict):
        from amussis.engine.plan_state import rewrite_plan_refs

        def tracked(value: str) -> str:
            nonlocal changed
            new = resolved.get(value)
            if new is None or new == value:
                return value
            changed += 1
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
