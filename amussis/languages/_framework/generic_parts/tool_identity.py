"""Stable identity helpers for generic external-tool entries."""

from __future__ import annotations

import hashlib
from typing import Any


def tool_entry_name(entry: dict[str, Any], smell_id: str) -> str:
    """Stable work-item name for one tool entry.

    An explicit ``id`` wins. Otherwise the fallback is
    ``{smell_id}::{sha1(message)[:8]}``: the message digest is the
    content key, so the identity survives line shifts while two
    different diagnostics stay distinct. KtLint entries carry their
    own ``id`` and never reach the fallback. Entries with no message
    fall back to the bare smell id (the occurrence pass disambiguates
    repeats within one scan).
    """
    explicit = entry.get("id")
    if explicit:
        return str(explicit)
    message = entry.get("message") or entry.get("summary") or ""
    if message:
        digest = hashlib.sha1(str(message).encode("utf-8")).hexdigest()[:8]
        return f"{smell_id}::{digest}"
    return smell_id


def entry_issue_detail(entry: dict[str, Any]) -> dict[str, Any] | None:
    """Issue detail for one tool entry, carrying the source line.

    Generic parsers emit ``{file, line, message}`` with no detail dict;
    the line must still land in ``detail.line`` (SARIF/display read it,
    and the occurrence pass sorts twins by it). Entry detail wins on
    conflicts except ``line``, which the entry's own line owns.
    """
    raw = entry.get("detail")
    base = raw if isinstance(raw, dict) else {}
    line = entry.get("line")
    if isinstance(line, int) and not isinstance(line, bool):
        return {**base, "line": line}
    return dict(base) or None


__all__ = ["entry_issue_detail", "tool_entry_name"]
