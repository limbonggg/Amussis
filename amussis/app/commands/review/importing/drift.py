"""Resolve the retained full review packet behind a payload's blind SHA."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from amussis.base.discovery.backup_rotation import read_document_bytes
from amussis.base.exception_sets import JSON_PARSE_EXCEPTIONS
from amussis.intelligence.review.blind_packet import build_blind_packet
from amussis.intelligence.review.importing.packet_read import (
    parse_retained_packet,
    read_sha256_matched_bytes,
)
from amussis.intelligence.review.runtime.paths import (
    review_packet_dir,
    review_packet_read_limit,
)

_BLIND_PACKET_GLOB = "review_packet_blind_*.json"


def _load_import_payload(import_file) -> dict | None:
    """Parse an import payload as a JSON object, degrading to None."""
    try:
        raw = json.loads(Path(import_file).read_text(encoding="utf-8"))
    except JSON_PARSE_EXCEPTIONS:
        return None
    return raw if isinstance(raw, dict) else None


def _declared_packet_sha(raw: dict) -> str:
    """Return the normalized packet SHA declared by the payload, if any."""
    for section in ("provenance", "reviewed_packet"):
        block = raw.get(section)
        if isinstance(block, dict):
            candidate = block.get("packet_sha256")
            if isinstance(candidate, str) and candidate.strip():
                return candidate.strip().lower()
    return ""


def _blind_packet_stamp(
    packet_dir: Path, supplied_sha: str, limit: int
) -> str:
    """Return the run stamp of the retained blind packet matching its SHA."""
    try:
        candidates = sorted(
            packet_dir.glob(_BLIND_PACKET_GLOB), reverse=True
        )
    except OSError:
        return ""
    for candidate_file in candidates:
        try:
            candidate_bytes = read_document_bytes(
                candidate_file, max_bytes=limit
            )
            if hashlib.sha256(candidate_bytes).hexdigest() == supplied_sha:
                return candidate_file.stem.removeprefix(
                    "review_packet_blind_"
                )
        except JSON_PARSE_EXCEPTIONS:
            continue
    return ""


def _verified_full_packet(
    packet_dir: Path, stamp: str, blind_packet: dict, limit: int
) -> dict | None:
    """Return the sibling full packet whose blind transform matches *blind_packet*."""
    sibling = packet_dir / f"holistic_packet_{stamp}.json"
    try:
        if not sibling.is_file():
            return None
        full = parse_retained_packet(
            read_document_bytes(sibling, max_bytes=limit)
        )
        if full is not None and (
            build_blind_packet(dict(full)) == blind_packet
        ):
            return full
    except JSON_PARSE_EXCEPTIONS:
        return None
    return None


def drift_packet_for_import(import_file) -> dict | None:
    """Return the retained full packet for the payload's blind SHA, or None.

    Drift context: read the payload's declared packet SHA
    (provenance or reviewed_packet), match retained blind bytes by
    content, then resolve the sibling full packet by shared run stamp
    (``holistic_packet_<stamp>.json`` beside ``review_packet_blind_
    <stamp>.json``). The full packet carries
    ``prepared_packet_contract`` — the retrospective flag the reviewer
    cannot self-declare honestly — and its blind transform hashes
    identically for drift evaluation. A sibling is accepted only when
    re-deriving its blind packet matches the retained blind packet
    content; otherwise the sibling is ignored and the blind packet itself
    is returned. Falls back to the blind packet when no sibling exists.
    Any miss degrades to None (no drift check).
    """
    raw = _load_import_payload(import_file)
    if raw is None:
        return None
    supplied_sha = _declared_packet_sha(raw)
    if not supplied_sha:
        return None
    packet_dir = review_packet_dir()
    packet_bytes = read_sha256_matched_bytes(packet_dir, supplied_sha)
    if packet_bytes is None:
        return None
    blind_packet = parse_retained_packet(packet_bytes)
    if blind_packet is None:
        return None
    limit = review_packet_read_limit()
    stamp = _blind_packet_stamp(packet_dir, supplied_sha, limit)
    if stamp:
        full = _verified_full_packet(packet_dir, stamp, blind_packet, limit)
        if full is not None:
            return full
    return blind_packet


__all__ = ["drift_packet_for_import"]
