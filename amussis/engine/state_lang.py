"""Resolve the language a state document belongs to.

Two sites used to answer this with their own precedence: the scorecard display
resolver (``scan_history`` > ``lang_capabilities`` > ``work_items``) and the
scoring denominator resolver (``scan_history`` > ``lang_capabilities``, no
findings fallback). Both now share the one documented order below; the scoring
side gained the last-resort findings fallback the display side already had.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def _lang_from_scan_history(state: Mapping[str, Any]) -> str | None:
    """The language of the most recent scan entry, or ``None``.

    Latest wins because the state's score is recomputed from the most recent
    scan; earlier entries describe a tree the document no longer reports on.
    """
    history = state.get("scan_history")
    if not isinstance(history, list):
        return None
    for entry in reversed(history):
        if not isinstance(entry, dict):
            continue
        lang = entry.get("lang")
        if isinstance(lang, str) and lang.strip():
            return lang.strip().lower()
    return None


def _lang_from_capabilities(state: Mapping[str, Any]) -> str | None:
    """The single capability key, or ``None`` when the answer would be a guess.

    ``lang_capabilities`` is written per scanned language, so a multi-language
    map cannot name *the* language of the state — only a one-entry map can.
    """
    capabilities = state.get("lang_capabilities")
    if not isinstance(capabilities, dict) or len(capabilities) != 1:
        return None
    only_lang = next(iter(capabilities.keys()))
    if isinstance(only_lang, str) and only_lang.strip():
        return only_lang.strip().lower()
    return None


def lang_from_issue_majority(issues: object) -> str | None:
    """The most common language among persisted findings, or ``None``.

    Findings are the weakest evidence — they can be imported, carried forward
    or span several languages — so a plurality vote is the last resort, never
    the first answer.
    """
    if not isinstance(issues, dict):
        return None
    counts: dict[str, int] = {}
    for issue in issues.values():
        if not isinstance(issue, dict):
            continue
        lang = issue.get("lang")
        if not isinstance(lang, str) or not lang.strip():
            continue
        key = lang.strip().lower()
        counts[key] = counts.get(key, 0) + 1
    if counts:
        return max(counts, key=counts.get)
    return None


def resolve_state_lang(state: Mapping[str, Any]) -> str | None:
    """Best-effort language key for a state document.

    One documented precedence, strongest evidence first:

    1. ``scan_history`` — the language the most recent scan ran under
       (:func:`_lang_from_scan_history`);
    2. ``lang_capabilities`` — only when exactly one language key is present
       (:func:`_lang_from_capabilities`);
    3. ``work_items`` — the majority language among persisted findings
       (:func:`lang_from_issue_majority`).

    ``None`` when no source can answer; callers treat it as "language
    unknown", never as a licence to guess.
    """
    return (
        _lang_from_scan_history(state)
        or _lang_from_capabilities(state)
        or lang_from_issue_majority(state.get("work_items"))
    )
