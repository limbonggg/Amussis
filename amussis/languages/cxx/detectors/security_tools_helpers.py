"""Pure helper predicates for C/C++ security tool normalization."""

from __future__ import annotations

import re

_UNSAFE_C_STRING_APIS = (
    "strcpy",
    "strcat",
    "sprintf",
    "vsprintf",
    "gets",
    "scanf",
    "sscanf",
    "fscanf",
)


def _entry_identity(entry: dict) -> tuple[str, str, str, str, int, str]:
    source = str(entry.get("source", "")).strip()
    check_id = str(entry.get("check_id", "")).strip()
    message = str(entry.get("message", "")).strip()
    filepath = str(entry.get("file", "")).strip()
    line = int(entry.get("line", 0) or 0)
    raw_severity = str(entry.get("severity", "warning")).strip().lower()
    return source, check_id, message, filepath, line, raw_severity


def _is_valid_security_entry(filepath: str, line: int, message: str) -> bool:
    return bool(filepath) and line > 0 and bool(message)


def _resolve_security_kind(normalized_kind: str | None, check_id: str) -> str:
    if normalized_kind:
        return normalized_kind
    return check_id or "security_finding"


def _format_diagnostic_summary(check_id: str, message: str) -> str:
    return f"[{check_id}] {message}" if check_id else message


def _detail_text(detail: dict, key: str) -> str:
    return str(detail.get(key) or "")


def _fallback_dedupe_subject(check_id: str, content: str, kind: str) -> str:
    return check_id or content or kind


def _command_injection_subject(text: str, check_id: str, content: str, kind: str) -> str:
    if "system" in text:
        return "system"
    return _fallback_dedupe_subject(check_id, content, kind)


def _unsafe_c_string_subject(text: str) -> str | None:
    for api in sorted(_UNSAFE_C_STRING_APIS, key=len, reverse=True):
        if re.search(rf"\b{re.escape(api)}\b", text):
            return api
    if "buffer" in text:
        return "buffer"
    return None


def _insecure_random_subject(text: str) -> str | None:
    if "rand" in text or "msc30" in text:
        return "rand"
    return None


def _weak_crypto_subject(text: str) -> str | None:
    if "md5" in text:
        return "md5"
    if "sha1" in text or "sha-1" in text:
        return "sha1"
    return None
