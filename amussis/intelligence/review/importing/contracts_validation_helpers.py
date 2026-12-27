"""Private helpers extracted from review issue contract validation.

The original ``contracts_validation`` module passes its ``globals()`` mapping
as ``env`` so monkeypatching its module-level caps or path helpers keeps
affecting the extracted logic exactly as before the split.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .contracts_types import ReviewIssuePayload


def _build_dismissed_issue_payload(
    issue: dict[str, Any],
    *,
    label: str,
    root: Path | None,
    fingerprint: str,
    errors: list[str],
    env: Mapping[str, Any],
) -> ReviewIssuePayload:
    """Validate dismissed-issue optional fields and build the payload."""
    length_problem = env["_length_problem"]
    normalized_text = env["_normalized_non_empty_text"]
    contained_concern_file = env["_contained_concern_file"]
    if problem := length_problem(
        label,
        "concern_fingerprint",
        fingerprint,
        env["_MAX_CONCERN_FINGERPRINT_CHARS"],
    ):
        errors.append(problem)
    normalized: ReviewIssuePayload = {
        "concern_verdict": "dismissed",
        "concern_fingerprint": fingerprint,
    }
    concern_type = normalized_text(issue.get("concern_type"))
    if concern_type is not None:
        if problem := length_problem(
            label,
            "concern_type",
            concern_type,
            env["_MAX_CONCERN_TYPE_CHARS"],
        ):
            errors.append(problem)
        normalized["concern_type"] = concern_type
    raw_concern_file = issue.get("concern_file")
    if root is not None:
        contained_file, reason = contained_concern_file(raw_concern_file, root)
        if reason is not None:
            errors.append(
                f"{label}.concern_file: {reason}: {raw_concern_file!r}"
            )
        elif contained_file is not None:
            normalized["concern_file"] = contained_file
    elif (concern_file := normalized_text(raw_concern_file)) is not None:
        normalized["concern_file"] = concern_file
    reasoning = normalized_text(issue.get("reasoning"))
    if reasoning is not None:
        if problem := length_problem(
            label,
            "reasoning",
            reasoning,
            env["_MAX_REASONING_CHARS"],
        ):
            errors.append(problem)
        normalized["reasoning"] = reasoning
    return normalized


def _validate_dimension(
    issue: dict[str, Any],
    *,
    label: str,
    allowed_dimensions: set[str] | None,
    errors: list[str],
    env: Mapping[str, Any],
) -> str | None:
    """Validate the issue dimension against the optional allowed set."""
    normalized_text = env["_normalized_non_empty_text"]
    dimension = normalized_text(issue.get("dimension"))
    if dimension is None:
        errors.append(f"{label}.dimension must be a non-empty string")
    elif allowed_dimensions is not None and dimension not in allowed_dimensions:
        safe_display = env["safe_display"]
        errors.append(
            f"{label}.dimension '{safe_display(dimension)}' is not allowed"
        )
    return dimension


def _validate_required_text_field(
    issue: dict[str, Any],
    field: str,
    *,
    label: str,
    cap: int,
    errors: list[str],
    env: Mapping[str, Any],
) -> str | None:
    """Validate a required non-empty text field against its length cap."""
    normalized_text = env["_normalized_non_empty_text"]
    length_problem = env["_length_problem"]
    value = normalized_text(issue.get(field))
    if value is None:
        errors.append(f"{label}.{field} must be a non-empty string")
    elif problem := length_problem(label, field, value, cap):
        errors.append(problem)
    return value


def _sanitize_review_issue_entry(
    entry: dict[str, Any],
    *,
    label: str,
    root: Path,
    problems: list[str],
    env: Mapping[str, Any],
) -> dict[str, Any]:
    """Truncate overlong fields and drop non-contained paths for one entry."""
    item = dict(entry)
    for field, cap in (
        ("identifier", env["_MAX_IDENTIFIER_CHARS"]),
        ("summary", env["_MAX_SUMMARY_CHARS"]),
        ("suggestion", env["_MAX_SUGGESTION_CHARS"]),
        ("reasoning", env["_MAX_REASONING_CHARS"]),
        ("concern_type", env["_MAX_CONCERN_TYPE_CHARS"]),
        ("concern_fingerprint", env["_MAX_CONCERN_FINGERPRINT_CHARS"]),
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
    # Normalize a bare-string evidence/related_files to a
    # one-element list. The parse boundary records the normalization
    # in _coverage_warnings (see parse.py) so it warns without
    # refusing the import; the validator normalizes identically.
    for _list_field in ("evidence", "related_files"):
        _raw_list = item.get(_list_field)
        if isinstance(_raw_list, str) and _raw_list.strip():
            item[_list_field] = [_raw_list.strip()]
    max_evidence_entry_chars = env["_MAX_EVIDENCE_ENTRY_CHARS"]
    max_evidence_entries = env["_MAX_EVIDENCE_ENTRIES"]
    max_evidence_lines = env["_MAX_EVIDENCE_LINES"]
    max_related_files = env["_MAX_RELATED_FILES"]
    evidence = item.get("evidence")
    if isinstance(evidence, list):
        cleaned_evidence: list[Any] = []
        for evidence_index, evidence_value in enumerate(evidence):
            if not isinstance(evidence_value, str):
                cleaned_evidence.append(evidence_value)
                continue
            text = evidence_value.strip()
            if len(text) > max_evidence_entry_chars:
                problems.append(
                    f"{label}.evidence[{evidence_index}] exceeds "
                    f"{max_evidence_entry_chars} characters "
                    f"(got {len(text)}); "
                    f"truncated to {max_evidence_entry_chars}"
                )
                cleaned_evidence.append(text[:max_evidence_entry_chars])
            else:
                cleaned_evidence.append(evidence_value)
        if len(cleaned_evidence) > max_evidence_entries:
            problems.append(
                f"{label}.evidence exceeds {max_evidence_entries} entries "
                f"(got {len(cleaned_evidence)}); "
                f"truncated to {max_evidence_entries} entries"
            )
            cleaned_evidence = cleaned_evidence[:max_evidence_entries]
        item["evidence"] = cleaned_evidence
    evidence_lines = item.get("evidence_lines")
    if isinstance(evidence_lines, list):
        cleaned_lines = [
            line
            for line in evidence_lines
            if isinstance(line, int) and not isinstance(line, bool)
        ]
        if len(cleaned_lines) > max_evidence_lines:
            problems.append(
                f"{label}.evidence_lines exceeds {max_evidence_lines} entries "
                f"(got {len(cleaned_lines)}); "
                f"truncated to {max_evidence_lines} entries"
            )
            cleaned_lines = cleaned_lines[:max_evidence_lines]
        item["evidence_lines"] = cleaned_lines
    related_files = item.get("related_files")
    if isinstance(related_files, list):
        normalize_file_entry = env["_normalize_file_entry"]
        contained_files: list[str] = []
        seen_files: set[str] = set()
        for file_index, raw_file in enumerate(related_files):
            normalized_file, reason = normalize_file_entry(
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
        if len(contained_files) > max_related_files:
            problems.append(
                f"{label}.related_files exceeds {max_related_files} entries "
                f"(got {len(contained_files)}); "
                f"truncated to {max_related_files} entries"
            )
            contained_files = contained_files[:max_related_files]
        item["related_files"] = contained_files
    if "concern_file" in item:
        contained_concern_file = env["_contained_concern_file"]
        raw_concern_file = item.get("concern_file")
        contained_file, concern_reason = contained_concern_file(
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
        contained_single_path = env["_contained_single_path"]
        raw_file_field = item.get("file")
        contained_file_field, file_reason = contained_single_path(
            raw_file_field, root
        )
        if file_reason is not None:
            problems.append(f"{label}.file {file_reason}: {raw_file_field!r}")
            del item["file"]
        elif contained_file_field is not None:
            item["file"] = contained_file_field
        else:
            del item["file"]
    return item
