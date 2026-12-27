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
from .contracts_validation_helpers import (
    _build_dismissed_issue_payload,
    _sanitize_review_issue_entry,
    _validate_dimension,
    _validate_required_text_field,
)
from .coverage import _normalize_file_entry, _resolved_project_root
from .review_payload_helpers import (
    _MAX_CONCERN_FINGERPRINT_CHARS,
    _MAX_CONCERN_TYPE_CHARS,
    _MAX_EVIDENCE_ENTRIES,
    _MAX_EVIDENCE_ENTRY_CHARS,
    _MAX_EVIDENCE_LINES,
    _MAX_IDENTIFIER_CHARS,
    _MAX_REASONING_CHARS,
    _MAX_RELATED_FILES,
    _MAX_SUGGESTION_CHARS,
    _MAX_SUMMARY_CHARS,
    _contained_concern_file,
    _contained_single_path,
    _length_problem,
    _normalized_non_empty_text,
    _normalized_non_empty_text_list,
    _validate_optional_text_fields,
    _validate_related_files,
)


def _validate_dismissed_issue(
    issue: dict[str, Any],
    *,
    label: str,
    root: Path | None,
) -> tuple[ReviewIssuePayload | None, list[str]]:
    dismissed_errors: list[str] = []
    fingerprint = _normalized_non_empty_text(issue.get("concern_fingerprint"))
    if fingerprint is None:
        return (
            None,
            [
                f"{label}.concern_fingerprint is required when concern_verdict='dismissed'"
            ],
        )
    normalized = _build_dismissed_issue_payload(
        issue,
        label=label,
        root=root,
        fingerprint=fingerprint,
        errors=dismissed_errors,
        env=globals(),
    )
    if dismissed_errors:
        return None, dismissed_errors
    return normalized, []


def _validate_scalar_fields(
    issue: dict[str, Any],
    *,
    label: str,
    allowed_dimensions: set[str] | None,
    errors: list[str],
) -> tuple[str | None, str | None, str | None, str | None, str]:
    dimension = _validate_dimension(
        issue,
        label=label,
        allowed_dimensions=allowed_dimensions,
        errors=errors,
        env=globals(),
    )
    identifier = _validate_required_text_field(
        issue,
        "identifier",
        label=label,
        cap=_MAX_IDENTIFIER_CHARS,
        errors=errors,
        env=globals(),
    )
    summary = _validate_required_text_field(
        issue,
        "summary",
        label=label,
        cap=_MAX_SUMMARY_CHARS,
        errors=errors,
        env=globals(),
    )
    suggestion = _validate_required_text_field(
        issue,
        "suggestion",
        label=label,
        cap=_MAX_SUGGESTION_CHARS,
        errors=errors,
        env=globals(),
    )

    confidence = _normalized_non_empty_text(issue.get("confidence"))
    confidence_text = confidence.lower() if confidence is not None else ""
    if confidence_text not in VALID_REVIEW_CONFIDENCE:
        errors.append(f"{label}.confidence must be one of: high, medium, low")
    return dimension, identifier, summary, suggestion, confidence_text


def _validate_evidence(
    issue: dict[str, Any],
    *,
    label: str,
    errors: list[str],
) -> list[str] | None:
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
    return evidence


def _validate_path_fields(
    issue: dict[str, Any],
    *,
    label: str,
    root: Path | None,
    errors: list[str],
) -> tuple[str | None, str | None]:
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
    return contained_concern_file, contained_file_field


def _validate_evidence_lines_and_kind(
    issue: dict[str, Any],
    *,
    label: str,
    errors: list[str],
) -> tuple[list[int], str | None]:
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
    return normalized_lines, kind_text


def _build_normalized_issue(
    issue: dict[str, Any],
    *,
    dimension: str | None,
    identifier: str | None,
    summary: str | None,
    confidence_text: str,
    suggestion: str | None,
    related_files: list[str] | None,
    evidence: list[str] | None,
    reasoning: str | None,
    concern_type: str | None,
    contained_concern_file: str | None,
    contained_file_field: str | None,
    normalized_lines: list[int],
    kind_text: str | None,
) -> ReviewIssuePayload:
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
    return normalized_payload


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
        return _validate_dismissed_issue(issue, label=label, root=root)

    errors: list[str] = []
    missing = [field for field in REVIEW_ISSUE_REQUIRED_FIELDS if field not in issue]
    if missing:
        errors.append(f"{label} missing required fields: {', '.join(missing)}")
        return None, errors

    dimension, identifier, summary, suggestion, confidence_text = (
        _validate_scalar_fields(
            issue,
            label=label,
            allowed_dimensions=allowed_dimensions,
            errors=errors,
        )
    )
    related_files = _validate_related_files(
        issue, label=label, root=root, errors=errors
    )
    evidence = _validate_evidence(issue, label=label, errors=errors)
    contained_concern_file, contained_file_field = _validate_path_fields(
        issue, label=label, root=root, errors=errors
    )
    reasoning, concern_type = _validate_optional_text_fields(
        issue, label=label, errors=errors
    )
    normalized_lines, kind_text = _validate_evidence_lines_and_kind(
        issue, label=label, errors=errors
    )

    if errors:
        return None, errors

    normalized_payload = _build_normalized_issue(
        issue,
        dimension=dimension,
        identifier=identifier,
        summary=summary,
        confidence_text=confidence_text,
        suggestion=suggestion,
        related_files=related_files,
        evidence=evidence,
        reasoning=reasoning,
        concern_type=concern_type,
        contained_concern_file=contained_concern_file,
        contained_file_field=contained_file_field,
        normalized_lines=normalized_lines,
        kind_text=kind_text,
    )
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
        cleaned_issues.append(
            _sanitize_review_issue_entry(
                entry,
                label=label,
                root=root,
                problems=problems,
                env=globals(),
            )
        )
    return cleaned_issues, problems


__all__ = ["sanitize_review_issue_payloads", "validate_review_issue_payload"]
