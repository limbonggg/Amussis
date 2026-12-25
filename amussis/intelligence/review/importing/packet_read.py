"""Retained review packet reads under shared directory and size caps."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from amussis.base.discovery.backup_rotation import read_document_bytes
from amussis.base.exception_sets import JSON_PARSE_EXCEPTIONS
from amussis.intelligence.review.runtime.paths import review_packet_read_limit

_BLIND_PACKET_GLOB = "review_packet_blind_*.json"


def read_sha256_matched_bytes(packet_dir: Path, supplied_sha: str) -> bytes | None:
    """Return the retained blind-packet bytes whose SHA-256 is *supplied_sha*.

    The stamped filename is only a hint; identity is the content itself. Every
    ``review_packet_blind_*.json`` in the directory is hashed, so a reviewer
    can never be joined against a packet merely because it is newest, and no
    payload- or artifact-supplied path is ever consulted. Files that vanish
    or cannot be read mid-scan simply do not match. Multiple matches are
    byte-identical by construction (a hash is a content address), so the
    first is every match; newest-first order never affects the result.
    """
    limit = review_packet_read_limit()
    try:
        candidates = sorted(packet_dir.glob(_BLIND_PACKET_GLOB), reverse=True)
    except OSError:
        return None
    for candidate in candidates:
        try:
            if not candidate.is_file():
                continue
            data = read_document_bytes(candidate, max_bytes=limit)
        except JSON_PARSE_EXCEPTIONS:
            continue
        if hashlib.sha256(data).hexdigest() == supplied_sha:
            return data
    return None


def parse_retained_packet(data: bytes) -> dict | None:
    """Parse matched blind-packet bytes back into the packet payload."""
    try:
        payload = json.loads(data.decode("utf-8"))
    except JSON_PARSE_EXCEPTIONS:
        return None
    return payload if isinstance(payload, dict) else None


__all__ = [
    "parse_retained_packet",
    "read_sha256_matched_bytes",
]
