"""Shared validation helpers for review issue import payloads."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from .coverage import (
    _contained_file_identity,
    _normalize_file_entry,
)


def _normalized_non_empty_text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text if text else None


def _normalized_non_empty_text_list(value: object) -> list[str] | None:
    # A bare string is a common single-entry shape (mirrors the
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


def _related_files_input(issue: dict[str, Any]) -> object:
    raw_related = issue.get("related_files")
    if isinstance(raw_related, str) and raw_related.strip():
        return [raw_related.strip()]
    return raw_related


def _contained_related_files(
    raw_related: list,
    *,
    label: str,
    root: Path,
    errors: list[str],
) -> list[str] | None:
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
    return contained_files or None


def _validate_related_files(
    issue: dict[str, Any],
    *,
    label: str,
    root: Path | None,
    errors: list[str],
) -> list[str] | None:
    raw_related = _related_files_input(issue)
    if root is not None and isinstance(raw_related, list):
        related_files = _contained_related_files(
            raw_related, label=label, root=root, errors=errors
        )
    else:
        related_files = _normalized_non_empty_text_list(issue.get("related_files"))
    if related_files is None:
        errors.append(f"{label}.related_files must contain at least one file path string")
    elif len(related_files) > _MAX_RELATED_FILES:
        errors.append(
            f"{label}.related_files exceeds {_MAX_RELATED_FILES} entries "
            f"(got {len(related_files)})"
        )
    return related_files


def _validate_optional_text_fields(
    issue: dict[str, Any],
    *,
    label: str,
    errors: list[str],
) -> tuple[str | None, str | None]:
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
    return reasoning, concern_type
