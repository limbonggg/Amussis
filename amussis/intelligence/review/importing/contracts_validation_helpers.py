"""Private helpers extracted from review issue contract validation.

The original ``contracts_validation`` module passes its ``globals()`` mapping
as ``env`` so monkeypatching its module-level caps or path helpers keeps
affecting the extracted logic exactly as before the split.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Literal

from .contracts_types import ReviewIssuePayload


def _add_optional_text_field(
    normalized: ReviewIssuePayload,
    issue: dict[str, Any],
    *,
    field: Literal["concern_type", "reasoning"],
    cap_key: Literal["_MAX_CONCERN_TYPE_CHARS", "_MAX_REASONING_CHARS"],
    label: str,
    errors: list[str],
    env: Mapping[str, Any],
) -> None:
    value = env["_normalized_non_empty_text"](issue.get(field))
    if value is None:
        return
    if problem := env["_length_problem"](label, field, value, env[cap_key]):
        errors.append(problem)
    normalized[field] = value


def _apply_dismissed_concern_file(
    normalized: ReviewIssuePayload,
    issue: dict[str, Any],
    *,
    label: str,
    root: Path | None,
    errors: list[str],
    env: Mapping[str, Any],
) -> None:
    raw_concern_file = issue.get("concern_file")
    if root is not None:
        contained_file, reason = env["_contained_concern_file"](
            raw_concern_file, root
        )
        if reason is not None:
            errors.append(
                f"{label}.concern_file: {reason}: {raw_concern_file!r}"
            )
        elif contained_file is not None:
            normalized["concern_file"] = contained_file
        return
    concern_file = env["_normalized_non_empty_text"](raw_concern_file)
    if concern_file is not None:
        normalized["concern_file"] = concern_file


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
    if problem := env["_length_problem"](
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
    _add_optional_text_field(
        normalized,
        issue,
        field="concern_type",
        cap_key="_MAX_CONCERN_TYPE_CHARS",
        label=label,
        errors=errors,
        env=env,
    )
    _apply_dismissed_concern_file(
        normalized,
        issue,
        label=label,
        root=root,
        errors=errors,
        env=env,
    )
    _add_optional_text_field(
        normalized,
        issue,
        field="reasoning",
        cap_key="_MAX_REASONING_CHARS",
        label=label,
        errors=errors,
        env=env,
    )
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


def _truncate_overlong_fields(
    item: dict[str, Any],
    *,
    label: str,
    problems: list[str],
    env: Mapping[str, Any],
) -> None:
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


def _drop_non_string_fields(
    item: dict[str, Any],
    *,
    label: str,
    problems: list[str],
) -> None:
    for field in ("reasoning", "concern_type", "concern_fingerprint"):
        if field in item and not isinstance(item[field], str):
            problems.append(f"{label}.{field} must be a string; dropped")
            del item[field]


def _normalize_list_fields(item: dict[str, Any]) -> None:
    # Normalize a bare-string evidence/related_files to a
    # one-element list. The parse boundary records the normalization
    # in _coverage_warnings (see parse.py) so it warns without
    # refusing the import; the validator normalizes identically.
    for list_field in ("evidence", "related_files"):
        raw_list = item.get(list_field)
        if isinstance(raw_list, str) and raw_list.strip():
            item[list_field] = [raw_list.strip()]


def _clean_evidence_entry(
    value: Any,
    index: int,
    *,
    label: str,
    limit: int,
    problems: list[str],
) -> Any:
    if not isinstance(value, str):
        return value
    text = value.strip()
    if len(text) <= limit:
        return value
    problems.append(
        f"{label}.evidence[{index}] exceeds {limit} characters "
        f"(got {len(text)}); truncated to {limit}"
    )
    return text[:limit]


def _clean_evidence(
    item: dict[str, Any],
    *,
    label: str,
    problems: list[str],
    env: Mapping[str, Any],
) -> None:
    evidence = item.get("evidence")
    if not isinstance(evidence, list):
        return
    limit = env["_MAX_EVIDENCE_ENTRY_CHARS"]
    cleaned_evidence = [
        _clean_evidence_entry(
            evidence_value,
            evidence_index,
            label=label,
            limit=limit,
            problems=problems,
        )
        for evidence_index, evidence_value in enumerate(evidence)
    ]
    max_evidence_entries = env["_MAX_EVIDENCE_ENTRIES"]
    if len(cleaned_evidence) > max_evidence_entries:
        problems.append(
            f"{label}.evidence exceeds {max_evidence_entries} entries "
            f"(got {len(cleaned_evidence)}); truncated to {max_evidence_entries} entries"
        )
        cleaned_evidence = cleaned_evidence[:max_evidence_entries]
    item["evidence"] = cleaned_evidence


def _clean_evidence_lines(
    item: dict[str, Any],
    *,
    label: str,
    problems: list[str],
    env: Mapping[str, Any],
) -> None:
    evidence_lines = item.get("evidence_lines")
    if not isinstance(evidence_lines, list):
        return
    cleaned_lines = [
        line
        for line in evidence_lines
        if isinstance(line, int) and not isinstance(line, bool)
    ]
    max_evidence_lines = env["_MAX_EVIDENCE_LINES"]
    if len(cleaned_lines) > max_evidence_lines:
        problems.append(
            f"{label}.evidence_lines exceeds {max_evidence_lines} entries "
            f"(got {len(cleaned_lines)}); truncated to {max_evidence_lines} entries"
        )
        cleaned_lines = cleaned_lines[:max_evidence_lines]
    item["evidence_lines"] = cleaned_lines


def _normalize_related_file(
    raw_file: Any,
    index: int,
    *,
    label: str,
    root: Path,
    problems: list[str],
    env: Mapping[str, Any],
) -> str | None:
    normalized_file, reason = env["_normalize_file_entry"](
        raw_file, project_root=root
    )
    if normalized_file is None:
        problems.append(
            f"{label}.related_files[{index}]: {reason}: {raw_file!r}"
        )
        return None
    return normalized_file


def _clean_related_files(
    item: dict[str, Any],
    *,
    label: str,
    root: Path,
    problems: list[str],
    env: Mapping[str, Any],
) -> None:
    related_files = item.get("related_files")
    if not isinstance(related_files, list):
        return
    contained_files: list[str] = []
    seen_files: set[str] = set()
    for file_index, raw_file in enumerate(related_files):
        normalized_file = _normalize_related_file(
            raw_file,
            file_index,
            label=label,
            root=root,
            problems=problems,
            env=env,
        )
        if normalized_file is None or normalized_file in seen_files:
            continue
        seen_files.add(normalized_file)
        contained_files.append(normalized_file)
    max_related_files = env["_MAX_RELATED_FILES"]
    if len(contained_files) > max_related_files:
        problems.append(
            f"{label}.related_files exceeds {max_related_files} entries "
            f"(got {len(contained_files)}); truncated to {max_related_files} entries"
        )
        contained_files = contained_files[:max_related_files]
    item["related_files"] = contained_files


def _apply_contained_field(
    item: dict[str, Any],
    *,
    field: str,
    checker: Callable[[Any, Path], tuple[str | None, str | None]],
    message_prefix: str,
    root: Path,
    problems: list[str],
) -> None:
    if field not in item:
        return
    raw_value = item.get(field)
    contained_value, reason = checker(raw_value, root)
    if reason is not None:
        problems.append(f"{message_prefix}{reason}: {raw_value!r}")
        del item[field]
    elif contained_value is not None:
        item[field] = contained_value
    else:
        del item[field]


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
    _truncate_overlong_fields(item, label=label, problems=problems, env=env)
    _drop_non_string_fields(item, label=label, problems=problems)
    _normalize_list_fields(item)
    _clean_evidence(item, label=label, problems=problems, env=env)
    _clean_evidence_lines(item, label=label, problems=problems, env=env)
    _clean_related_files(
        item,
        label=label,
        root=root,
        problems=problems,
        env=env,
    )
    _apply_contained_field(
        item,
        field="concern_file",
        checker=env["_contained_concern_file"],
        message_prefix=f"{label}.concern_file: ",
        root=root,
        problems=problems,
    )
    _apply_contained_field(
        item,
        field="file",
        checker=env["_contained_single_path"],
        message_prefix=f"{label}.file ",
        root=root,
        problems=problems,
    )
    return item
