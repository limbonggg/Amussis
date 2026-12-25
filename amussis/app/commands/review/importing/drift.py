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
    try:
        raw = json.loads(Path(import_file).read_text(encoding="utf-8"))
    except JSON_PARSE_EXCEPTIONS:
        return None
    if not isinstance(raw, dict):
        return None
    supplied_sha = ""
    for section in ("provenance", "reviewed_packet"):
        block = raw.get(section)
        if isinstance(block, dict):
            candidate = block.get("packet_sha256")
            if isinstance(candidate, str) and candidate.strip():
                supplied_sha = candidate.strip().lower()
                break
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
    stamp = ""
    try:
        for candidate_file in sorted(
            packet_dir.glob(_BLIND_PACKET_GLOB), reverse=True
        ):
            try:
                candidate_bytes = read_document_bytes(
                    candidate_file, max_bytes=limit
                )
                if hashlib.sha256(candidate_bytes).hexdigest() == supplied_sha:
                    stamp = candidate_file.stem.removeprefix(
                        "review_packet_blind_"
                    )
                    break
            except JSON_PARSE_EXCEPTIONS:
                continue
    except OSError:
        stamp = ""
    if stamp:
        sibling = packet_dir / f"holistic_packet_{stamp}.json"
        try:
            if sibling.is_file():
                full = parse_retained_packet(
                    read_document_bytes(sibling, max_bytes=limit)
                )
                if full is not None and (
                    build_blind_packet(dict(full)) == blind_packet
                ):
                    return full
        except JSON_PARSE_EXCEPTIONS:
            pass
    return blind_packet


__all__ = ["drift_packet_for_import"]
