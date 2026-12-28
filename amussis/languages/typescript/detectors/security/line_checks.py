"""Line-level TypeScript security checks."""

from __future__ import annotations

import re
from pathlib import Path

from amussis.languages._framework.base.signal_patterns import SERVICE_ROLE_TOKEN_RE
from amussis.languages.typescript.detectors.security.entries import _make_security_entry
from amussis.languages.typescript.detectors.security.patterns import (
    _ATOB_JWT_RE,
    _CREATE_CLIENT_RE,
    _DANGEROUS_HTML_RE,
    _DEV_CRED_RE,
    _EVAL_PATTERNS,
    _INNER_HTML_RE,
    _JWT_PAYLOAD_RE,
    _OPEN_REDIRECT_RE,
)


def _context_window(lines: list[str], line_num: int) -> str:
    return "\n".join(lines[max(0, line_num - 3) : min(len(lines), line_num + 3)])


def _append_security_issue(
    line_issues: list[dict[str, object]],
    *,
    filepath: str,
    line_num: int,
    line: str,
    check_id: str,
    summary: str,
    severity: str,
    confidence: str,
    remediation: str,
) -> None:
    line_issues.append(
        _make_security_entry(
            filepath,
            line_num,
            line,
            check_id=check_id,
            summary=summary,
            severity=severity,
            confidence=confidence,
            remediation=remediation,
        )
    )


def _append_pattern_issue(
    line_issues: list[dict[str, object]],
    pattern: re.Pattern[str],
    line: str,
    *,
    filepath: str,
    line_num: int,
    check_id: str,
    summary: str,
    severity: str,
    confidence: str,
    remediation: str,
) -> None:
    if pattern.search(line):
        _append_security_issue(
            line_issues,
            filepath=filepath,
            line_num=line_num,
            line=line,
            check_id=check_id,
            summary=summary,
            severity=severity,
            confidence=confidence,
            remediation=remediation,
        )


def _check_service_role(
    line_issues: list[dict[str, object]],
    *,
    filepath: str,
    line_num: int,
    lines: list[str],
    line: str,
    is_server_only: bool,
) -> None:
    if not _CREATE_CLIENT_RE.search(line):
        return
    if not SERVICE_ROLE_TOKEN_RE.search(_context_window(lines, line_num)) or is_server_only:
        return
    _append_security_issue(
        line_issues,
        filepath=filepath,
        line_num=line_num,
        line=line,
        check_id="service_role_on_client",
        summary="Supabase service role key used in client code",
        severity="critical",
        confidence="high",
        remediation="Never use SERVICE_ROLE key outside server-only code - use anon key + RLS on clients",
    )


def _append_markup_injection_issues(
    line_issues: list[dict[str, object]],
    *,
    filepath: str,
    line_num: int,
    line: str,
) -> None:
    _append_pattern_issue(
        line_issues,
        _EVAL_PATTERNS,
        line,
        filepath=filepath,
        line_num=line_num,
        check_id="eval_injection",
        summary="eval() or new Function() - potential code injection",
        severity="critical",
        confidence="high",
        remediation="Avoid eval/new Function - use safer alternatives (JSON.parse, Map, etc.)",
    )
    _append_pattern_issue(
        line_issues,
        _DANGEROUS_HTML_RE,
        line,
        filepath=filepath,
        line_num=line_num,
        check_id="dangerously_set_inner_html",
        summary="dangerouslySetInnerHTML - XSS risk if data is untrusted",
        severity="high",
        confidence="medium",
        remediation="Sanitize HTML with DOMPurify before using dangerouslySetInnerHTML",
    )
    _append_pattern_issue(
        line_issues,
        _INNER_HTML_RE,
        line,
        filepath=filepath,
        line_num=line_num,
        check_id="innerHTML_assignment",
        summary="Direct .innerHTML assignment - XSS risk",
        severity="high",
        confidence="medium",
        remediation="Use textContent for text or sanitize HTML with DOMPurify",
    )


def _check_dev_credentials(
    line_issues: list[dict[str, object]],
    *,
    filepath: str,
    line_num: int,
    line: str,
    normalized_path: str,
    has_dev_guard: bool,
) -> None:
    if not _DEV_CRED_RE.search(line):
        return
    is_dev_file = "/dev/" in normalized_path or "dev." in Path(filepath).name
    if is_dev_file and has_dev_guard:
        return
    _append_security_issue(
        line_issues,
        filepath=filepath,
        line_num=line_num,
        line=line,
        check_id="dev_credentials_env",
        summary="Sensitive credential exposed via VITE_ environment variable",
        severity="medium",
        confidence="medium",
        remediation="Sensitive credentials should never be in client-accessible VITE_ env vars",
    )


def _check_unverified_jwt(
    line_issues: list[dict[str, object]],
    *,
    filepath: str,
    line_num: int,
    lines: list[str],
    line: str,
) -> None:
    if not _ATOB_JWT_RE.search(line):
        return
    if not _JWT_PAYLOAD_RE.search(_context_window(lines, line_num)):
        return
    _append_security_issue(
        line_issues,
        filepath=filepath,
        line_num=line_num,
        line=line,
        check_id="unverified_jwt_decode",
        summary="JWT decoded with atob() without signature verification",
        severity="critical",
        confidence="high",
        remediation="Use auth.getUser() or a JWT library that verifies signatures",
    )


def _line_security_issues(
    *,
    filepath: str,
    normalized_path: str,
    lines: list[str],
    line_num: int,
    line: str,
    is_server_only: bool,
    has_dev_guard: bool,
) -> list[dict[str, object]]:
    """Detect per-line security patterns and return issues."""
    line_issues: list[dict[str, object]] = []
    _check_service_role(
        line_issues,
        filepath=filepath,
        line_num=line_num,
        lines=lines,
        line=line,
        is_server_only=is_server_only,
    )
    _append_markup_injection_issues(
        line_issues, filepath=filepath, line_num=line_num, line=line
    )
    _check_dev_credentials(
        line_issues,
        filepath=filepath,
        line_num=line_num,
        line=line,
        normalized_path=normalized_path,
        has_dev_guard=has_dev_guard,
    )
    _append_pattern_issue(
        line_issues,
        _OPEN_REDIRECT_RE,
        line,
        filepath=filepath,
        line_num=line_num,
        check_id="open_redirect",
        summary="Potential open redirect: user-controlled data assigned to window.location",
        severity="medium",
        confidence="medium",
        remediation="Validate redirect URLs against an allowlist before redirecting",
    )
    _check_unverified_jwt(
        line_issues,
        filepath=filepath,
        line_num=line_num,
        lines=lines,
        line=line,
    )
    return line_issues


__all__ = ["_line_security_issues"]
