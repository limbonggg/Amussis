"""C#-specific security detectors."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path

from amussis.base.text_utils import mask_string_literals, strip_c_style_comments

from amussis.engine.detectors.security import rules as security_detector_mod
from amussis.engine.contracts.zones import FileZoneMap, Zone

logger = logging.getLogger(__name__)

_SQL_INTERPOLATION_RE = re.compile(
    r"\b(?:SqlCommand|Execute(?:Reader|NonQuery|Scalar)?)\s*\([^)]*\$\"",
    re.IGNORECASE,
)
_SQL_CONCAT_RE = re.compile(
    r"\b(?:SqlCommand|Execute(?:Reader|NonQuery|Scalar)?)\s*\([^)]*(?:\+|string\.Format)",
    re.IGNORECASE,
)
_RNG_CALL_RE = re.compile(r"\bnew\s+Random\s*\(\s*\)")

_SECURITY_CONTEXT_RE = re.compile(
    r"(?:(?<![A-Za-z0-9])|(?-i:(?<=[a-z])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])))"
    r"(?:token|password|secret|key|nonce|salt|otp)(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_DISABLED_TLS_VERIFY_RE = re.compile(
    r"ServerCertificateValidationCallback\s*\+=\s*\([^)]*\)\s*=>\s*true",
    re.IGNORECASE,
)
_BINARY_FORMATTER_RE = re.compile(
    r"\bBinaryFormatter\b|\bSoapFormatter\b",
    re.IGNORECASE,
)


def _file_needs_security_scan(
    filepath: str, zone_map: FileZoneMap | None
) -> bool:
    if not filepath.endswith(".cs"):
        return False
    if zone_map is None:
        return True
    return zone_map.get(filepath) not in (Zone.GENERATED, Zone.VENDOR)


def _read_csharp_source(filepath: str) -> str | None:
    try:
        return Path(filepath).read_text(errors="replace")
    except OSError as exc:
        logger.debug(
            "Skipping unreadable C# file %s in security detector: %s", filepath, exc
        )
        return None


@dataclass(frozen=True)
class _SecuritySite:
    """One source line and the entry list it appends findings to."""

    entries: list[dict]
    filepath: str
    line_num: int
    line: str

    def append(
        self,
        *,
        check_id: str,
        summary: str,
        severity: str,
        confidence: str,
        remediation: str,
    ) -> None:
        self.entries.append(
            security_detector_mod.make_security_entry(
                self.filepath,
                self.line_num,
                self.line,
                security_detector_mod.SecurityRule(
                    check_id=check_id,
                    summary=summary,
                    severity=severity,
                    confidence=confidence,
                    remediation=remediation,
                ),
            )
        )


def _append_sql_injection_entry(site: _SecuritySite, sql_line: str) -> None:
    if _SQL_INTERPOLATION_RE.search(sql_line) or _SQL_CONCAT_RE.search(sql_line):
        site.append(
            check_id="sql_injection",
            summary="Potential SQL injection: dynamic SQL command construction",
            severity="critical",
            confidence="high",
            remediation="Use parameterized SQL commands with SqlParameter.",
        )


def _append_insecure_random_entry(site: _SecuritySite, code_line: str) -> None:
    if _RNG_CALL_RE.search(code_line) and _SECURITY_CONTEXT_RE.search(site.line):
        site.append(
            check_id="insecure_random",
            summary="Insecure random in security-sensitive context",
            severity="medium",
            confidence="medium",
            remediation="Use RandomNumberGenerator.GetBytes or a cryptographic RNG.",
        )


def _append_weak_crypto_entry(site: _SecuritySite, code_line: str) -> None:
    if _DISABLED_TLS_VERIFY_RE.search(code_line):
        site.append(
            check_id="weak_crypto_tls",
            summary="TLS certificate validation disabled",
            severity="high",
            confidence="high",
            remediation="Remove custom callback or validate certificates properly.",
        )


def _append_unsafe_deserialization_entry(site: _SecuritySite, code_line: str) -> None:
    if _BINARY_FORMATTER_RE.search(code_line):
        site.append(
            check_id="unsafe_deserialization",
            summary="Unsafe formatter usage may enable insecure deserialization",
            severity="high",
            confidence="medium",
            remediation="Use safe serializers (System.Text.Json) instead of BinaryFormatter/SoapFormatter.",
        )


def _collect_file_entries(filepath: str, content: str) -> list[dict]:
    entries: list[dict] = []
    lines = content.splitlines()
    stripped_content = strip_c_style_comments(content)
    code_lines = mask_string_literals(stripped_content).splitlines()
    sql_lines = stripped_content.splitlines()
    for line_num, line in enumerate(lines, 1):
        stripped = line.lstrip()
        if stripped.startswith("//"):
            continue
        code_line = code_lines[line_num - 1] if line_num <= len(code_lines) else line
        sql_line = sql_lines[line_num - 1] if line_num <= len(sql_lines) else line
        site = _SecuritySite(entries, filepath, line_num, line)
        _append_sql_injection_entry(site, sql_line)
        _append_insecure_random_entry(site, code_line)
        _append_weak_crypto_entry(site, code_line)
        _append_unsafe_deserialization_entry(site, code_line)
    return entries


def detect_csharp_security(
    files: list[str],
    zone_map: FileZoneMap | None,
) -> tuple[list[dict], int]:
    """Detect C#-specific security issues. Returns (entries, files_scanned)."""
    entries: list[dict] = []
    scanned = 0
    for filepath in files:
        if not _file_needs_security_scan(filepath, zone_map):
            continue
        content = _read_csharp_source(filepath)
        if content is None:
            continue
        scanned += 1
        entries.extend(_collect_file_entries(filepath, content))
    return entries, scanned
