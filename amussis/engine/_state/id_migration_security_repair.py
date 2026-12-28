"""Stored-content recovery and legacy id repair for security records.

Shared by :mod:`amussis.engine._state.id_migration_security`: the v3 re-key
and the already-v4 reconcile both need positive bandit provenance and the
old/new digest pair derived from stored content. Kept as a sibling so both
modules stay under the 500-line convention; the public names remain on
``id_migration_security``.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from typing import Any

from amussis.engine.contracts.security_identity import (
    identity_content,
    split_line_number,
)

_BANDIT_TEST_ID_RE = re.compile(r"^B\d+$")
_DIGEST_RE = re.compile(r"^([0-9a-f]{16})(#\d+)?$")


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


def _record_line(detail: dict[str, Any]) -> int | None:
    raw = detail.get("line")
    return raw if isinstance(raw, int) and not isinstance(raw, bool) else None


def _scan_numbered_lines(
    lines: list[str], capped: bool
) -> tuple[list[tuple[int, int]], bool, bool]:
    numbered: list[tuple[int, int]] = []
    tolerated_tail = False
    unnumbered = False
    for index, raw in enumerate(lines):
        if not raw:
            continue
        parsed = split_line_number(raw)
        if parsed is not None:
            numbered.append((parsed[0], index))
            continue
        # A capped block can end mid-prefix; tolerate only that last line.
        if capped and index == len(lines) - 1:
            tolerated_tail = True
        else:
            unnumbered = True
    return numbered, unnumbered, tolerated_tail


def _single_numbered_line_ambiguous(
    numbered: list[tuple[int, int]], line: int, tolerated_tail: bool
) -> bool:
    return len(numbered) == 1 and numbered[0][0] == line and not tolerated_tail


def _numbered_line_complete(
    numbered: list[tuple[int, int]],
    *,
    line: int,
    line_count: int,
    capped: bool,
    complete_tail: bool,
) -> bool:
    if not any(number != line for number, _index in numbered):
        return False
    for number, index in numbered:
        if number == line:
            return not capped or index < line_count - 1 or complete_tail
    return False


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
    numbered, unnumbered, tolerated_tail = _scan_numbered_lines(lines, capped)
    if unnumbered and numbered:
        return False
    if not numbered and not capped:
        return True
    if _single_numbered_line_ambiguous(numbered, line, tolerated_tail):
        return complete_tail
    return _numbered_line_complete(
        numbered,
        line=line,
        line_count=len(lines),
        capped=capped,
        complete_tail=complete_tail,
    )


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


def _parse_security_id(
    issue_id: str,
) -> tuple[list[str], re.Match[str]] | None:
    parts = issue_id.split("::")
    if len(parts) < 5 or parts[0] != "security" or parts[2] != "security":
        return None
    match = _DIGEST_RE.match(parts[4])
    if match is None:
        return None
    return parts, match


def _repairable_record_detail(item: object) -> dict[str, Any] | None:
    detail = item.get("detail") if isinstance(item, dict) else None
    if not isinstance(detail, dict):
        return None
    if "check_id" in detail:
        # C++ security-tools ids keep their dedupe token and are never
        # re-keyed from stored content.
        return None
    if not _bandit_provenance(detail):
        return None
    return detail


def _rekeyed_id(parts: list[str], digest: str, occurrence: str) -> str:
    return "::".join(parts[:4] + [digest + occurrence] + parts[5:])


def _security_id_pair(
    issue_id: str, item: dict[str, Any]
) -> tuple[str, str] | None:
    """``(old spelling, new spelling)`` for one record, or ``None``.

    Derived from the stored content whichever scheme the current id uses, so
    stale plan refs can be repaired even after the records were re-keyed.
    """
    parsed = _parse_security_id(issue_id)
    if parsed is None:
        return None
    parts, match = parsed
    record_detail = _repairable_record_detail(item)
    if record_detail is None:
        return None
    digests = _security_digests(
        record_detail.get("content"), _record_line(record_detail)
    )
    if digests is None:
        return None
    old_digest, new_digest = digests
    occurrence = match.group(2) or ""
    if match.group(1) == old_digest:
        return issue_id, _rekeyed_id(parts, new_digest, occurrence)
    if match.group(1) == new_digest:
        return _rekeyed_id(parts, old_digest, occurrence), issue_id
    return None


def _occurrence_id_parts(
    issue_id: str, old_id: str
) -> tuple[list[str], list[str], re.Match[str], re.Match[str]] | None:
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
    return parts, old_parts, current, old


def _id_with_digest(parts: list[str], digest: str) -> str:
    return "::".join(parts[:4] + [digest] + parts[5:])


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
    parsed = _occurrence_id_parts(issue_id, old_id)
    if parsed is None:
        return None
    parts, old_parts, current, old = parsed
    base_id = _id_with_digest(parts, current.group(1))
    if base_id == issue_id or base_id not in live_ids:
        return None
    undosed = _id_with_digest(old_parts, old.group(1))
    if undosed == old_id or undosed in live_ids:
        return None
    return undosed
