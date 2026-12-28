"""Parsing helpers for cluster triage output."""

from __future__ import annotations

import re
from dataclasses import dataclass

ISSUE_ID_RE = re.compile(r"[a-z_]+::[a-f0-9]{8,}")
BRACKET_SHORT_ID_RE = re.compile(r"\[([a-z0-9_]{6,16})\]")


@dataclass(frozen=True)
class ShortIdMaps:
    """Exact-case reflect maps alongside lowercase-normalized observe maps.

    Hex keys are omitted permanently once ambiguous, so a later colliding ID
    cannot reinsert a key that an earlier collision removed.
    """

    exact_buckets: dict[str, list[str]]
    normalized_buckets: dict[str, list[str]]
    exact_hex_map: dict[str, str]
    short_hex_map: dict[str, str]


_HEX_SUFFIX_RE = re.compile(r"[0-9a-f]{8,}")


def _record_unique_hex(
    hex_map: dict[str, str],
    ambiguous: set[str],
    hex_key: str,
    valid_id: str,
) -> None:
    if hex_key in ambiguous or not _HEX_SUFFIX_RE.fullmatch(hex_key):
        return
    existing = hex_map.get(hex_key)
    if existing is None:
        hex_map[hex_key] = valid_id
    elif existing != valid_id:
        hex_map.pop(hex_key, None)
        ambiguous.add(hex_key)


def build_short_id_maps(valid_ids: set[str]) -> ShortIdMaps:
    """Build exact-case reflect maps and lowercase-normalized observe maps."""
    exact_buckets: dict[str, list[str]] = {}
    normalized_buckets: dict[str, list[str]] = {}
    exact_hex_map: dict[str, str] = {}
    short_hex_map: dict[str, str] = {}
    ambiguous_exact_hex: set[str] = set()
    ambiguous_normalized_hex: set[str] = set()
    for valid_id in sorted(valid_ids):
        suffix = valid_id.rsplit("::", 1)[-1]
        if not suffix:
            continue
        exact_buckets.setdefault(suffix, []).append(valid_id)
        normalized = suffix.lower()
        normalized_buckets.setdefault(normalized, []).append(valid_id)
        _record_unique_hex(exact_hex_map, ambiguous_exact_hex, suffix, valid_id)
        _record_unique_hex(
            short_hex_map, ambiguous_normalized_hex, normalized, valid_id
        )
    return ShortIdMaps(
        exact_buckets=exact_buckets,
        normalized_buckets=normalized_buckets,
        exact_hex_map=exact_hex_map,
        short_hex_map=short_hex_map,
    )


def _literal_issue_citations(text: str, valid_ids: set[str]) -> set[str]:
    return {valid_id for valid_id in valid_ids if valid_id in text}


def _short_issue_id_map(valid_ids: set[str]) -> dict[str, str]:
    short_map: dict[str, str] = {}
    ambiguous_short: set[str] = set()
    for valid_id in valid_ids:
        suffix = valid_id.rsplit("::", 1)[-1]
        short = suffix[:8].lower()
        if not short:
            continue
        existing = short_map.get(short)
        if existing is None:
            short_map[short] = valid_id
        elif existing != valid_id:
            ambiguous_short.add(short)

    for short in ambiguous_short:
        short_map.pop(short, None)
    return short_map


def _bracketed_short_id_citations(text: str, valid_ids: set[str]) -> set[str]:
    short_map = _short_issue_id_map(valid_ids)
    cited: set[str] = set()
    for short in BRACKET_SHORT_ID_RE.findall(text.lower()):
        mapped = short_map.get(short)
        if mapped:
            cited.add(mapped)
    return cited


def _full_issue_id_citations(text: str, valid_ids: set[str]) -> set[str]:
    return {
        match.group()
        for match in ISSUE_ID_RE.finditer(text)
        if match.group() in valid_ids
    }


def _hex_suffix_citations(text: str, valid_ids: set[str]) -> set[str]:
    exact_hex_map = build_short_id_maps(valid_ids).exact_hex_map
    cited: set[str] = set()
    for token in re.findall(r"[0-9a-f]{8,}", text):
        issue_id = exact_hex_map.get(token)
        if issue_id:
            cited.add(issue_id)
    return cited


def extract_issue_citations(text: str, valid_ids: set[str]) -> set[str]:
    """Extract issue IDs cited in free text.

    Matches full issue IDs (e.g. ``review::abcdef12``) or unambiguous bare
    lowercase hex suffixes that correspond to exactly one known issue.
    """
    if not text or not valid_ids:
        return set()

    cited: set[str] = set()
    cited.update(_literal_issue_citations(text, valid_ids))
    cited.update(_bracketed_short_id_citations(text, valid_ids))
    cited.update(_full_issue_id_citations(text, valid_ids))
    cited.update(_hex_suffix_citations(text, valid_ids))
    return cited

__all__ = ["ISSUE_ID_RE", "ShortIdMaps", "build_short_id_maps", "extract_issue_citations"]
