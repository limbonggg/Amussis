"""Validation and normalization helpers for review issue import entries."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from amussis.base.output.terminal import safe_display

from .contracts_types import (
    REVIEW_ISSUE_REQUIRED_FIELDS,
    VALID_REVIEW_CONFIDENCE,
    ReviewIssuePayload,
)
from .coverage import (
    _contained_file_identity,
    _normalize_file_entry,
    _resolved_project_root,
)


def _normalized_non_empty_text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text if text else None


def _normalized_non_empty_text_list(value: object) -> list[str] | None:
    # RV-P1-1: a bare string is a common single-entry shape (mirrors the
    # judgment strengths leniency in assessments._clean_judgment). It is
    # normalized to a one-element list at this parse boundary instead of
    # refusing the whole payload; the sanitize step records the warning
    # so the normalization is visible, never silent.
    if isinstance(value, str):
        text = value.strip()
        return [text] if text else None
    if not isinstance(value, list):
        return None
    cleaned = [str(item).strip() for item in value if isinstance(item, str) and item.strip()]
    return cleaned if cleaned else None


# Length caps at the import boundary. Legitimate reviewer output is a
# one-line summary, a slug identifier, and short evidence/suggestion text;
# these caps keep multiples of headroom over that while refusing the
# multi-thousand-character dumps a buggy agent can emit.
_MAX_IDENTIFIER_CHARS = 256
_MAX_SUMMARY_CHARS = 2000
_MAX_SUGGESTION_CHARS = 4000
_MAX_EVIDENCE_ENTRY_CHARS = 4000
_MAX_REASONING_CHARS = 4000
_MAX_CONCERN_TYPE_CHARS = 256
_MAX_CONCERN_FINGERPRINT_CHARS = 256
_MAX_EVIDENCE_ENTRIES = 100
_MAX_RELATED_FILES = 100
_MAX_EVIDENCE_LINES = 100


def _length_problem(label: str, field: str, text: str, cap: int) -> str | None:
    if len(text) <= cap:
        return None
    return f"{label}.{field} exceeds {cap} characters (got {len(text)})"


def _contained_concern_file(
    raw: object,
    root: Path,
) -> tuple[str | None, str | None]:
    """(normalized, None), (None, None) if absent, else (None, reason)."""
    if raw is None:
        return None, None
    if isinstance(raw, str) and not raw.strip():
        return None, None
    return _normalize_file_entry(raw, project_root=root)


def _contained_single_path(
    raw: object,
    root: Path,
) -> tuple[str | None, str | None]:
    """Like ``_contained_concern_file`` but absolute in-project paths pass.

    Used for the optional ``file`` field, whose per-file import legitimately
    carries absolute in-project spellings. Blank/absent is ``(None, None)``;
    a non-contained value is ``(None, reason)``.
    """
    if raw is None:
        return None, None
    if isinstance(raw, str) and not raw.strip():
        return None, None
    identity = _contained_file_identity(raw, project_root=root)
    if identity is None:
        return None, "is not contained in the project root"
    return identity[1], None


def validate_review_issue_payload(
    issue: object,
    *,
    label: str,
    allowed_dimensions: set[str] | None = None,
    allow_dismissed: bool = True,
    project_root: Path | str | None = None,
) -> tuple[ReviewIssuePayload | None, list[str]]:
    """Validate and normalize one review issue payload entry.

    Text fields are length-capped unconditionally. Path containment
    (``related_files``/``concern_file`` resolved inside ``project_root``,
    reusing the coverage ``files_read`` helper) applies only when
    ``project_root`` is supplied; callers on the import path always
    supply it.
    """
    if not isinstance(issue, dict):
        return None, [f"{label} must be an object"]

    root: Path | None = None
    if project_root is not None:
        root = _resolved_project_root(project_root)
        if root is None:
            return None, [
                f"{label}: project root could not be resolved for path validation"
            ]

    dismissed = issue.get("concern_verdict") == "dismissed"
    if dismissed and not allow_dismissed:
        return None, [f"{label}.concern_verdict='dismissed' is not allowed here"]

    if dismissed:
        dismissed_errors: list[str] = []
        fingerprint = _normalized_non_empty_text(issue.get("concern_fingerprint"))
        if fingerprint is None:
            return (
                None,
                [
                    f"{label}.concern_fingerprint is required when concern_verdict='dismissed'"
                ],
            )
        if problem := _length_problem(
            label,
            "concern_fingerprint",
            fingerprint,
            _MAX_CONCERN_FINGERPRINT_CHARS,
        ):
            dismissed_errors.append(problem)
        normalized: ReviewIssuePayload = {
            "concern_verdict": "dismissed",
            "concern_fingerprint": fingerprint,
        }
        concern_type = _normalized_non_empty_text(issue.get("concern_type"))
        if concern_type is not None:
            if problem := _length_problem(
                label, "concern_type", concern_type, _MAX_CONCERN_TYPE_CHARS
            ):
                dismissed_errors.append(problem)
            normalized["concern_type"] = concern_type
        raw_concern_file = issue.get("concern_file")
        if root is not None:
            contained_file, reason = _contained_concern_file(raw_concern_file, root)
            if reason is not None:
                dismissed_errors.append(
                    f"{label}.concern_file: {reason}: {raw_concern_file!r}"
                )
            elif contained_file is not None:
                normalized["concern_file"] = contained_file
        elif (concern_file := _normalized_non_empty_text(raw_concern_file)) is not None:
            normalized["concern_file"] = concern_file
        reasoning = _normalized_non_empty_text(issue.get("reasoning"))
        if reasoning is not None:
            if problem := _length_problem(
                label, "reasoning", reasoning, _MAX_REASONING_CHARS
            ):
                dismissed_errors.append(problem)
            normalized["reasoning"] = reasoning
        if dismissed_errors:
            return None, dismissed_errors
        return normalized, []

    errors: list[str] = []
    missing = [field for field in REVIEW_ISSUE_REQUIRED_FIELDS if field not in issue]
    if missing:
        errors.append(f"{label} missing required fields: {', '.join(missing)}")
        return None, errors

    dimension = _normalized_non_empty_text(issue.get("dimension"))
    if dimension is None:
        errors.append(f"{label}.dimension must be a non-empty string")
    elif allowed_dimensions is not None and dimension not in allowed_dimensions:
        errors.append(
            f"{label}.dimension '{safe_display(dimension)}' is not allowed"
        )

    identifier = _normalized_non_empty_text(issue.get("identifier"))
    if identifier is None:
        errors.append(f"{label}.identifier must be a non-empty string")
    elif (
        problem := _length_problem(
            label, "identifier", identifier, _MAX_IDENTIFIER_CHARS
        )
    ):
        errors.append(problem)

    summary = _normalized_non_empty_text(issue.get("summary"))
    if summary is None:
        errors.append(f"{label}.summary must be a non-empty string")
    elif (
        problem := _length_problem(label, "summary", summary, _MAX_SUMMARY_CHARS)
    ):
        errors.append(problem)

    suggestion = _normalized_non_empty_text(issue.get("suggestion"))
    if suggestion is None:
        errors.append(f"{label}.suggestion must be a non-empty string")
    elif (
        problem := _length_problem(
            label, "suggestion", suggestion, _MAX_SUGGESTION_CHARS
        )
    ):
        errors.append(problem)

    confidence = _normalized_non_empty_text(issue.get("confidence"))
    confidence_text = confidence.lower() if confidence is not None else ""
    if confidence_text not in VALID_REVIEW_CONFIDENCE:
        errors.append(f"{label}.confidence must be one of: high, medium, low")

    related_files: list[str] | None
    raw_related = issue.get("related_files")
    if isinstance(raw_related, str) and raw_related.strip():
        raw_related = [raw_related.strip()]
    if root is not None and isinstance(raw_related, list):
        contained_files: list[str] = []
        seen_files: set[str] = set()
        for index, raw_file in enumerate(raw_related):
            normalized_file, reason = _normalize_file_entry(raw_file, project_root=root)
            if normalized_file is None:
                errors.append(f"{label}.related_files[{index}]: {reason}: {raw_file!r}")
                continue
            if normalized_file in seen_files:
                continue
            seen_files.add(normalized_file)
            contained_files.append(normalized_file)
        related_files = contained_files or None
    else:
        related_files = _normalized_non_empty_text_list(issue.get("related_files"))
    if related_files is None:
        errors.append(f"{label}.related_files must contain at least one file path string")
    elif len(related_files) > _MAX_RELATED_FILES:
        errors.append(
            f"{label}.related_files exceeds {_MAX_RELATED_FILES} entries "
            f"(got {len(related_files)})"
        )

    evidence = _normalized_non_empty_text_list(issue.get("evidence"))
    if evidence is None:
        errors.append(f"{label}.evidence must contain at least one concrete evidence string")
    else:
        if len(evidence) > _MAX_EVIDENCE_ENTRIES:
            errors.append(
                f"{label}.evidence exceeds {_MAX_EVIDENCE_ENTRIES} entries "
                f"(got {len(evidence)})"
            )
        for index, evidence_text in enumerate(evidence):
            if len(evidence_text) > _MAX_EVIDENCE_ENTRY_CHARS:
                errors.append(
                    f"{label}.evidence[{index}] exceeds "
                    f"{_MAX_EVIDENCE_ENTRY_CHARS} characters (got {len(evidence_text)})"
                )

    contained_concern_file: str | None = None
    raw_concern_file = issue.get("concern_file")
    if root is not None:
        contained_concern_file, reason = _contained_concern_file(raw_concern_file, root)
        if reason is not None:
            errors.append(f"{label}.concern_file: {reason}: {raw_concern_file!r}")
    else:
        contained_concern_file = _normalized_non_empty_text(raw_concern_file)

    contained_file_field: str | None = None
    raw_file_field = issue.get("file")
    if root is not None:
        contained_file_field, file_reason = _contained_single_path(
            raw_file_field, root
        )
        if file_reason is not None:
            errors.append(f"{label}.file {file_reason}: {raw_file_field!r}")
    else:
        contained_file_field = _normalized_non_empty_text(raw_file_field)

    reasoning = _normalized_non_empty_text(issue.get("reasoning"))
    if reasoning is not None and (
        problem := _length_problem(label, "reasoning", reasoning, _MAX_REASONING_CHARS)
    ):
        errors.append(problem)
    concern_type = _normalized_non_empty_text(issue.get("concern_type"))
    if concern_type is not None and (
        problem := _length_problem(
            label, "concern_type", concern_type, _MAX_CONCERN_TYPE_CHARS
        )
    ):
        errors.append(problem)
    concern_fingerprint = _normalized_non_empty_text(issue.get("concern_fingerprint"))
    if concern_fingerprint is not None and (
        problem := _length_problem(
            label,
            "concern_fingerprint",
            concern_fingerprint,
            _MAX_CONCERN_FINGERPRINT_CHARS,
        )
    ):
        errors.append(problem)
    evidence_lines = issue.get("evidence_lines")
    normalized_lines: list[int] = []
    if isinstance(evidence_lines, list):
        normalized_lines = [
            line
            for line in evidence_lines
            if isinstance(line, int) and not isinstance(line, bool)
        ]
        if len(normalized_lines) > _MAX_EVIDENCE_LINES:
            errors.append(
                f"{label}.evidence_lines exceeds {_MAX_EVIDENCE_LINES} entries "
                f"(got {len(normalized_lines)})"
            )

    kind_text = _normalized_non_empty_text(issue.get("kind"))
    if kind_text is not None and (
        problem := _length_problem(label, "kind", kind_text, _MAX_CONCERN_TYPE_CHARS)
    ):
        errors.append(problem)

    if errors:
        return None, errors

    normalized_payload: ReviewIssuePayload = {
        "dimension": dimension or "",
        "identifier": identifier or "",
        "summary": summary or "",
        "confidence": confidence_text,
        "suggestion": suggestion or "",
        "related_files": related_files or [],
        "evidence": evidence or [],
    }
    if issue.get("concern_verdict") == "confirmed":
        normalized_payload["concern_verdict"] = "confirmed"
    if reasoning is not None:
        normalized_payload["reasoning"] = reasoning
    if concern_type is not None:
        normalized_payload["concern_type"] = concern_type
    if contained_concern_file is not None:
        normalized_payload["concern_file"] = contained_concern_file
    if contained_file_field is not None:
        normalized_payload["file"] = contained_file_field
    if normalized_lines:
        normalized_payload["evidence_lines"] = normalized_lines
    if kind_text is not None:
        normalized_payload["kind"] = kind_text.lower()
    return normalized_payload, []


def sanitize_review_issue_payloads(
    issues: list[Any],
    *,
    project_root: Path | str,
) -> tuple[list[Any], list[str]]:
    """Truncate overlong issue text and drop non-contained path entries.

    Returns ``(cleaned, problems)`` with one problem string per truncation
    or dropped entry. Callers refuse the whole payload when problems exist
    (strict) or keep ``cleaned`` and surface the problems as warnings
    (``--allow-partial``), mirroring ``validate_dimension_coverage``.
    Entries that are not objects, and fields with the wrong shape, pass
    through untouched for the schema validator to report.
    """
    root = _resolved_project_root(project_root)
    if root is None:
        return list(issues), [
            "project root could not be resolved for path validation"
        ]
    cleaned_issues: list[Any] = []
    problems: list[str] = []
    for idx, entry in enumerate(issues):
        label = f"issues[{idx}]"
        if not isinstance(entry, dict):
            cleaned_issues.append(entry)
            continue
        item = dict(entry)
        for field, cap in (
            ("identifier", _MAX_IDENTIFIER_CHARS),
            ("summary", _MAX_SUMMARY_CHARS),
            ("suggestion", _MAX_SUGGESTION_CHARS),
            ("reasoning", _MAX_REASONING_CHARS),
            ("concern_type", _MAX_CONCERN_TYPE_CHARS),
            ("concern_fingerprint", _MAX_CONCERN_FINGERPRINT_CHARS),
        ):
            value = item.get(field)
            if not isinstance(value, str):
                continue
            text = value.strip()
            if len(text) > cap:
                problems.append(
                    f"{label}.{field} exceeds {cap} characters "
                    f"(got {len(text)}); truncated to {cap}"
                )
                item[field] = text[:cap]
        for field in ("reasoning", "concern_type", "concern_fingerprint"):
            if field in item and not isinstance(item[field], str):
                problems.append(f"{label}.{field} must be a string; dropped")
                del item[field]
        # RV-P1-1: normalize a bare-string evidence/related_files to a
        # one-element list. The parse boundary records the normalization
        # in _coverage_warnings (see parse.py) so it warns without
        # refusing the import; the validator normalizes identically.
        for _list_field in ("evidence", "related_files"):
            _raw_list = item.get(_list_field)
            if isinstance(_raw_list, str) and _raw_list.strip():
                item[_list_field] = [_raw_list.strip()]
        evidence = item.get("evidence")
        if isinstance(evidence, list):
            cleaned_evidence: list[Any] = []
            for evidence_index, evidence_value in enumerate(evidence):
                if not isinstance(evidence_value, str):
                    cleaned_evidence.append(evidence_value)
                    continue
                text = evidence_value.strip()
                if len(text) > _MAX_EVIDENCE_ENTRY_CHARS:
                    problems.append(
                        f"{label}.evidence[{evidence_index}] exceeds "
                        f"{_MAX_EVIDENCE_ENTRY_CHARS} characters "
                        f"(got {len(text)}); "
                        f"truncated to {_MAX_EVIDENCE_ENTRY_CHARS}"
                    )
                    cleaned_evidence.append(text[:_MAX_EVIDENCE_ENTRY_CHARS])
                else:
                    cleaned_evidence.append(evidence_value)
            if len(cleaned_evidence) > _MAX_EVIDENCE_ENTRIES:
                problems.append(
                    f"{label}.evidence exceeds {_MAX_EVIDENCE_ENTRIES} entries "
                    f"(got {len(cleaned_evidence)}); "
                    f"truncated to {_MAX_EVIDENCE_ENTRIES} entries"
                )
                cleaned_evidence = cleaned_evidence[:_MAX_EVIDENCE_ENTRIES]
            item["evidence"] = cleaned_evidence
        evidence_lines = item.get("evidence_lines")
        if isinstance(evidence_lines, list):
            cleaned_lines = [
                line
                for line in evidence_lines
                if isinstance(line, int) and not isinstance(line, bool)
            ]
            if len(cleaned_lines) > _MAX_EVIDENCE_LINES:
                problems.append(
                    f"{label}.evidence_lines exceeds {_MAX_EVIDENCE_LINES} entries "
                    f"(got {len(cleaned_lines)}); "
                    f"truncated to {_MAX_EVIDENCE_LINES} entries"
                )
                cleaned_lines = cleaned_lines[:_MAX_EVIDENCE_LINES]
            item["evidence_lines"] = cleaned_lines
        related_files = item.get("related_files")
        if isinstance(related_files, list):
            contained_files: list[str] = []
            seen_files: set[str] = set()
            for file_index, raw_file in enumerate(related_files):
                normalized_file, reason = _normalize_file_entry(
                    raw_file, project_root=root
                )
                if normalized_file is None:
                    problems.append(
                        f"{label}.related_files[{file_index}]: {reason}: {raw_file!r}"
                    )
                    continue
                if normalized_file in seen_files:
                    continue
                seen_files.add(normalized_file)
                contained_files.append(normalized_file)
            if len(contained_files) > _MAX_RELATED_FILES:
                problems.append(
                    f"{label}.related_files exceeds {_MAX_RELATED_FILES} entries "
                    f"(got {len(contained_files)}); "
                    f"truncated to {_MAX_RELATED_FILES} entries"
                )
                contained_files = contained_files[:_MAX_RELATED_FILES]
            item["related_files"] = contained_files
        if "concern_file" in item:
            raw_concern_file = item.get("concern_file")
            contained_file, concern_reason = _contained_concern_file(
                raw_concern_file, root
            )
            if concern_reason is not None:
                problems.append(
                    f"{label}.concern_file: {concern_reason}: {raw_concern_file!r}"
                )
                del item["concern_file"]
            elif contained_file is not None:
                item["concern_file"] = contained_file
            else:
                del item["concern_file"]
        if "file" in item:
            raw_file_field = item.get("file")
            contained_file_field, file_reason = _contained_single_path(
                raw_file_field, root
            )
            if file_reason is not None:
                problems.append(f"{label}.file {file_reason}: {raw_file_field!r}")
                del item["file"]
            elif contained_file_field is not None:
                item["file"] = contained_file_field
            else:
                del item["file"]
        cleaned_issues.append(item)
    return cleaned_issues, problems


__all__ = ["sanitize_review_issue_payloads", "validate_review_issue_payload"]
