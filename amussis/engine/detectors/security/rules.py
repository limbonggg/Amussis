"""Security issue rule metadata and issue builders."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from amussis.base.discovery.file_paths import rel_to_project
from amussis.base.text_utils import mask_string_literals
from amussis.engine.detectors.patterns.security import LOG_CALLS as _LOG_CALLS
from amussis.engine.detectors.patterns.security import RANDOM_CALLS as _RANDOM_CALLS
from amussis.engine.detectors.patterns.security import (
    SECRET_FORMAT_PATTERNS as _SECRET_FORMAT_PATTERNS,
)
from amussis.engine.detectors.patterns.security import (
    SECRET_NAME_RE as _SECRET_NAME_RE,
)
from amussis.engine.detectors.patterns.security import SECRET_NAMES as _SECRET_NAMES
from amussis.engine.detectors.patterns.security import (
    SECURITY_CONTEXT_WORDS as _SECURITY_CONTEXT_WORDS,
)
from amussis.engine.detectors.patterns.security import (
    SENSITIVE_IN_LOG as _SENSITIVE_IN_LOG,
)
from amussis.engine.detectors.patterns.security import (
    WEAK_CRYPTO_PATTERNS as _WEAK_CRYPTO_PATTERNS,
)
from amussis.engine.detectors.patterns.security import (
    is_env_lookup as _is_env_lookup,
)
from amussis.engine.detectors.patterns.security import (
    is_placeholder as _is_placeholder,
)


@dataclass(frozen=True)
class SecurityRule:
    """Metadata describing one detector issue shape."""

    check_id: str
    summary: str
    severity: str
    confidence: str
    remediation: str


def _slug(text: str) -> str:
    """Dash-separated lowercase form of a rule label, for use in issue names."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")

def _occurrences(count: int, labels: list[str]) -> list[str | None]:
    """Per-entry name discriminators for one rule family on one line.

    ``name`` is ``security::<check_id>::<path>::<line>`` — constant for a rule
    family while the caller iterates that family's matches — and ``make_issue``
    turns it into the issue ID. Two matches of one family on the same line
    therefore shared an ID, and the issue store kept only the second: an AWS
    key was silently dropped when a GitHub token sat on the same line.

    Only the ambiguous case is suffixed. A line with a single finding keeps the
    unsuffixed name, so the IDs of the overwhelmingly common case do not churn
    (users' suppressed and resolved rows are keyed by them).
    """
    if count < 2:
        return [None] * count
    return [f"{index}-{label}" for index, label in enumerate(labels, 1)]

def make_security_entry(
    filepath: str,
    line: int,
    content: str,
    rule: SecurityRule,
    *,
    occurrence: str | None = None,
) -> dict[str, Any]:
    """Build a security issue entry dict."""
    rel_path = rel_to_project(filepath)
    name = f"security::{rule.check_id}::{rel_path}::{line}"
    if occurrence:
        name = f"{name}::{occurrence}"
    return {
        "file": filepath,
        "name": name,
        "tier": 2,
        "confidence": rule.confidence,
        "summary": rule.summary,
        "detail": {
            "kind": rule.check_id,
            "severity": rule.severity,
            "line": line,
            "content": content[:200],
            "remediation": rule.remediation,
        },
    }


def _secret_format_entries(
    filepath: str,
    line_num: int,
    line: str,
    is_test: bool,
) -> list[dict[str, Any]]:
    confidence = "medium" if is_test else "high"
    matched = [
        (label, severity, remediation)
        for label, pattern, severity, remediation in _SECRET_FORMAT_PATTERNS
        if pattern.search(line)
    ]
    occurrences = _occurrences(len(matched), [_slug(label) for label, _, _ in matched])
    return [
        make_security_entry(
            filepath,
            line_num,
            line,
            SecurityRule(
                check_id="hardcoded_secret_value",
                summary=f"Hardcoded {label} detected",
                severity=severity,
                confidence=confidence,
                remediation=remediation,
            ),
            occurrence=occurrence,
        )
        for occurrence, (label, severity, remediation) in zip(
            occurrences, matched, strict=True
        )
    ]


def _secret_name_entries(
    filepath: str,
    line_num: int,
    line: str,
    is_test: bool,
) -> list[dict[str, Any]]:
    confidence = "medium" if is_test else "high"
    var_names: list[str] = []
    for secret_match in _SECRET_NAME_RE.finditer(line):
        var_name = secret_match.group(1)
        value = secret_match.group(3)
        if not _SECRET_NAMES.search(var_name):
            continue
        if _is_env_lookup(line):
            continue
        if _is_placeholder(value):
            continue
        var_names.append(var_name)
    occurrences = _occurrences(len(var_names), var_names)
    return [
        make_security_entry(
            filepath,
            line_num,
            line,
            SecurityRule(
                check_id="hardcoded_secret_name",
                summary=f"Hardcoded secret in variable '{var_name}'",
                severity="high",
                confidence=confidence,
                remediation="Move secret to environment variable or secrets manager",
            ),
            occurrence=occurrence,
        )
        for occurrence, var_name in zip(occurrences, var_names, strict=True)
    ]


def _insecure_random_entries(
    filepath: str,
    line_num: int,
    line: str,
    code_line: str | None = None,
) -> list[dict[str, Any]]:
    """Flag a random call in a security context, never prose inside a string.

    The rule looks for a dangerous *call*, so its match must see code with
    string contents blanked. The entry's ``detail.content`` still shows the
    original line. ``code_line`` lets callers supply a whole-file masked view
    (so multi-line strings are handled); the single-line fallback covers direct
    rule callers.
    """
    code = mask_string_literals(line) if code_line is None else code_line
    # The call must be executable code, but the security context may be a
    # string literal (e.g. cfg["secret"] or os.environ["AUTH_TOKEN"]). Only
    # the call side gets the masked view; loosening neither side changes
    # sensitivity for genuine findings.
    if not (_RANDOM_CALLS.search(code) and _SECURITY_CONTEXT_WORDS.search(line)):
        return []
    return [
        make_security_entry(
            filepath,
            line_num,
            line,
            SecurityRule(
                check_id="insecure_random",
                summary="Insecure random used in security context",
                severity="medium",
                confidence="medium",
                remediation="Use secrets.token_hex() (Python), crypto.randomUUID() (JS), or random_bytes() (PHP)",
            ),
        )
    ]


def _weak_crypto_entries(
    filepath: str,
    line_num: int,
    line: str,
) -> list[dict[str, Any]]:
    matched = [
        (label, severity, remediation)
        for pattern, label, severity, remediation in _WEAK_CRYPTO_PATTERNS
        if pattern.search(line)
    ]
    occurrences = _occurrences(len(matched), [_slug(label) for label, _, _ in matched])
    return [
        make_security_entry(
            filepath,
            line_num,
            line,
            SecurityRule(
                check_id="weak_crypto_tls",
                summary=label,
                severity=severity,
                confidence="high",
                remediation=remediation,
            ),
            occurrence=occurrence,
        )
        for occurrence, (label, severity, remediation) in zip(
            occurrences, matched, strict=True
        )
    ]


def _sensitive_log_entries(
    filepath: str,
    line_num: int,
    line: str,
) -> list[dict[str, Any]]:
    if not (_LOG_CALLS.search(line) and _SENSITIVE_IN_LOG.search(line)):
        return []
    return [
        make_security_entry(
            filepath,
            line_num,
            line,
            SecurityRule(
                check_id="log_sensitive",
                summary="Sensitive data may be logged",
                severity="medium",
                confidence="medium",
                remediation="Remove sensitive data from log statements",
            ),
        )
    ]
