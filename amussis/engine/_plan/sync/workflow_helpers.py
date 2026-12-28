"""Pure helpers for workflow gate sync metadata."""

from __future__ import annotations

from typing import Any


def payload_packet_sha256(import_payload: dict[str, Any] | None) -> str:
    if not isinstance(import_payload, dict):
        return ""
    raw_provenance = import_payload.get("provenance")
    if not isinstance(raw_provenance, dict):
        return ""
    return str(raw_provenance.get("packet_sha256", "")).strip()


def recorded_import_file(
    import_file: str | None,
    issues_only_audit: dict[str, Any] | None,
) -> str:
    if isinstance(import_file, str) and import_file.strip():
        return import_file.strip()
    if isinstance(issues_only_audit, dict):
        return str(issues_only_audit.get("import_file", "")).strip()
    return ""


def audit_string_field(audit: dict[str, Any] | None, key: str) -> str:
    if not isinstance(audit, dict):
        return ""
    return str(audit.get(key, "")).strip()


def provenance_packet_sha256(import_payload: dict[str, Any]) -> str:
    provenance = import_payload.get("provenance")
    if not isinstance(provenance, dict):
        return ""
    return str(provenance.get("packet_sha256", "")).strip()


def hash_mismatch_reason(
    expected_hash: str, current_hash: str
) -> tuple[bool, str] | None:
    if not expected_hash or not current_hash:
        return None
    if current_hash == expected_hash:
        return True, ""
    return False, f"expected packet_sha256 {expected_hash}, got {current_hash}"


def subjective_queued_blocks_communicate(
    policy: Any, *, defer: bool
) -> bool:
    if not defer or policy is None:
        return False
    return bool(policy.unscored_ids or policy.stale_ids)
