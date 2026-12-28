"""Low-level packet and digest helpers for review import policy."""

from __future__ import annotations

import hashlib
import hmac
from pathlib import Path
from typing import Any, TypeGuard

from amussis.base.discovery import backup_rotation
from amussis.intelligence.review.importing.contracts_models import (
    AssessmentProvenanceModel,
)
from amussis.intelligence.review.importing.packet_read import (
    read_sha256_matched_bytes,
)
from amussis.intelligence.review.runtime.paths import (
    legacy_blind_packet_path,
    review_packet_dir,
    review_packet_read_limit,
    runtime_project_root,
)


def _is_sha256_hex(raw: object) -> TypeGuard[str]:
    return (
        isinstance(raw, str)
        and len(raw) == 64
        and all(ch in "0123456789abcdefABCDEF" for ch in raw)
    )


def packet_hmac_hex(data: bytes, key: bytes) -> str:
    """Return the HMAC-SHA256 of *data* under *key*, as lowercase hex."""
    return hmac.new(key, data, hashlib.sha256).hexdigest()


def _read_packet_bytes(path: Path) -> bytes | None:
    """Read a provenance-named packet under the retained-dir and size caps."""
    try:
        resolved = path.resolve()
        legacy = legacy_blind_packet_path().resolve()
        packet_dir = review_packet_dir().resolve()
        if resolved != legacy and not resolved.is_relative_to(packet_dir):
            return None
        if not resolved.is_file():
            return None
        return backup_rotation.read_document_bytes(
            resolved, max_bytes=review_packet_read_limit()
        )
    except (OSError, RuntimeError, ValueError):
        return None


def _resolve_packet_path(raw_path: object) -> Path | None:
    """Resolve a caller-supplied packet path inside the retained dir.

    Packet identity is the SHA-256 content address everywhere.
    A supplied path is accepted only as a *hint* confined to
    ``review_packet_dir`` (or the legacy unstamped path); the bytes are
    then matched by content (see ``_assessment_provenance_status``), so
    two identity systems can no longer disagree about which packet a
    submission used.
    """
    if not isinstance(raw_path, str):
        return None
    text = raw_path.strip()
    if not text:
        return None
    try:
        path = Path(text).expanduser()
        resolved_path = path if path.is_absolute() else runtime_project_root() / path
        resolved = resolved_path.resolve()
        if resolved == legacy_blind_packet_path().resolve():
            return resolved
        if resolved.is_relative_to(review_packet_dir().resolve()):
            return resolved
    except (OSError, RuntimeError, ValueError):
        return None
    return None


def _untrusted_provenance(
    reason: str, import_file: str
) -> AssessmentProvenanceModel:
    return AssessmentProvenanceModel(
        trusted=False, reason=reason, import_file=import_file
    )


def _read_sha_matched_packet_bytes(supplied_sha: str) -> bytes | None:
    """Return retained blind-packet bytes whose SHA-256 is *supplied_sha*.

    Content-addressed join: the stamped filename is only a
    hint; identity is the bytes themselves. Delegates to the one shared
    implementation (``packet_read.read_sha256_matched_bytes``) so provenance
    and coverage can never disagree on which packet a SHA names.
    """
    return read_sha256_matched_bytes(review_packet_dir(), supplied_sha)


def _resolve_packet_identity(
    packet_hash: str, packet_path: Path | None
) -> tuple[bytes, str | None]:
    # Identity is the SHA content address. Resolve bytes by
    # content match against the retained packets (the coverage join's
    # rule); a path hint, when given, must name those same bytes.
    packet_bytes = _read_sha_matched_packet_bytes(str(packet_hash))
    if packet_bytes is None and packet_path is not None:
        packet_bytes = _read_packet_bytes(packet_path)
    if packet_bytes is None:
        return (
            b"",
            "blind packet not found or unreadable: no retained packet "
            f"matches packet_sha256 {str(packet_hash)[:12]}...",
        )
    observed_hash = hashlib.sha256(packet_bytes).hexdigest()
    if observed_hash != packet_hash:
        return (
            b"",
            "blind packet hash mismatch "
            f"(expected {packet_hash[:12]}..., got {observed_hash[:12]}...)",
        )
    return packet_bytes, None
