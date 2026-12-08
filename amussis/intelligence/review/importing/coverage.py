"""Validation and persistence for reviewer-reported dimension coverage.

The reviewer reports, per dimension, which files it read and how much a batch
cost. That data is untrusted input until it passes this boundary: a path is
kept only when it is project-relative and resolves inside the project root
(symlink escapes fail closed), and only for a dimension the language scores.
There is deliberately no existence check and no file read -- the engine shows
these paths, it does not use them, so containment is the entire safety
property.

Nothing here performs I/O. The command layer reads ``query.json`` once (before
the mutation door) and hands the parsed packet to
:func:`expected_evidence_from_query`; persistence happens inside the caller's
existing state transaction. The packet's evidence list is copied into the state
entry because the import itself rewrites ``query.json`` with its outcome, so a
display-time re-join would find no batches.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from amussis.intelligence.review.dimensions import normalize_dimension_name

_WINDOWS_DRIVE_PATTERN = re.compile(r"^[A-Za-z]:")

_DIMENSION_COVERAGE_SHAPE_ERROR = "dimension_coverage must be an object when provided"
_RUNNER_USAGE_SHAPE_ERROR = "runner_usage must be an object when provided"


def _resolved_project_root(project_root: Path | str) -> Path | None:
    try:
        return Path(project_root).resolve()
    except (OSError, RuntimeError, ValueError):
        return None


def _normalize_file_entry(
    value: object,
    *,
    project_root: Path,
) -> tuple[str | None, str | None]:
    """Return ``(normalized_path, None)`` or ``(None, reason)`` for one entry."""
    if not isinstance(value, str):
        return None, "must be a string"
    text = value.strip().replace("\\", "/")
    if not text:
        return None, "is empty"
    if (
        text.startswith("/")
        or Path(text).is_absolute()
        or _WINDOWS_DRIVE_PATTERN.match(text)
    ):
        return None, "must be relative to the project root"
    if any(part in {".", ".."} for part in text.split("/")):
        return None, "must not contain '.' or '..' segments"
    try:
        resolved = (project_root / text).resolve()
    except (OSError, RuntimeError, ValueError):
        return None, "could not be resolved"
    if not resolved.is_relative_to(project_root):
        return None, "resolves outside the project root"
    return text, None


def validate_dimension_coverage(
    raw: object,
    *,
    valid_dimensions: set[str] | frozenset[str],
    project_root: Path | str,
) -> tuple[dict[str, dict[str, list[str]]], list[str]]:
    """Validate self-reported per-dimension file lists.

    Returns ``(cleaned_entries, problems)``. Entries and individual file paths
    that fail are described in ``problems``; ``cleaned_entries`` contains only
    the surviving valid data. Callers decide whether problems refuse the whole
    payload (strict) or drop just the invalid items (``--allow-partial``).

    ``valid_dimensions`` is the language's *scored* dimension set. An empty set
    disables whitelist enforcement, mirroring assessment-key validation when
    no language is available.
    """
    if not isinstance(raw, Mapping):
        return {}, [_DIMENSION_COVERAGE_SHAPE_ERROR]

    root = _resolved_project_root(project_root)
    if root is None:
        return {}, [
            "dimension_coverage could not be validated: project root is unresolvable"
        ]

    problems: list[str] = []
    cleaned: dict[str, dict[str, list[str]]] = {}
    seen_dimensions: set[str] = set()
    for raw_dimension, entry in raw.items():
        label = f"dimension_coverage[{raw_dimension!r}]"
        canonical = (
            normalize_dimension_name(raw_dimension)
            if isinstance(raw_dimension, str)
            else ""
        )
        if not canonical:
            problems.append(f"{label}: dimension name is empty or unusable")
            continue
        if canonical in seen_dimensions:
            problems.append(
                f"dimension_coverage contains multiple spellings for "
                f"{canonical!r} (duplicate {raw_dimension!r}); keep exactly one "
                "spelling so one import cannot silently overwrite another"
            )
            continue
        seen_dimensions.add(canonical)
        if valid_dimensions and canonical not in valid_dimensions:
            valid_rendered = ", ".join(sorted(valid_dimensions))
            problems.append(
                f"{label}: {canonical!r} is not a dimension this language "
                f"scores; valid dimensions: {valid_rendered}"
            )
            continue
        if not isinstance(entry, Mapping):
            problems.append(f"{label}: entry must be an object")
            continue
        raw_files = entry.get("files_read")
        if not isinstance(raw_files, list):
            problems.append(
                f"{label}.files_read: must be an array of project-relative paths"
            )
            continue

        files: list[str] = []
        seen_files: set[str] = set()
        for index, raw_file in enumerate(raw_files):
            normalized, reason = _normalize_file_entry(raw_file, project_root=root)
            if normalized is None:
                problems.append(
                    f"{label}.files_read[{index}]: {reason}: {raw_file!r}"
                )
                continue
            if normalized in seen_files:
                continue
            seen_files.add(normalized)
            files.append(normalized)
        cleaned[canonical] = {"files_read": files}
    return cleaned, problems


def _is_non_negative_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_finite_non_negative_number(value: object) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return value >= 0
    if isinstance(value, float):
        return math.isfinite(value) and value >= 0
    return False


def validate_runner_usage(
    raw: object,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Validate per-batch runner cost metadata.

    Batch keys are not validated against packet names (the engine cannot know
    harness naming). Known inner keys are type-checked; unknown inner keys are
    dropped without complaint so the persisted shape stays tight. An entry with
    a known key of the wrong type is dropped whole.
    """
    if not isinstance(raw, Mapping):
        return {}, [_RUNNER_USAGE_SHAPE_ERROR]

    problems: list[str] = []
    cleaned: dict[str, dict[str, Any]] = {}
    for raw_key, entry in raw.items():
        if not isinstance(raw_key, str) or not raw_key:
            problems.append(
                f"runner_usage key {raw_key!r}: batch name must be a non-empty string"
            )
            continue
        label = f"runner_usage[{raw_key!r}]"
        if not isinstance(entry, Mapping):
            problems.append(f"{label}: entry must be an object")
            continue

        clean: dict[str, Any] = {}
        invalid: list[str] = []
        if "model" in entry:
            if isinstance(entry["model"], str):
                clean["model"] = entry["model"]
            else:
                invalid.append("'model' must be a string")
        for field_name in ("tokens_in", "tokens_out"):
            if field_name in entry:
                if _is_non_negative_int(entry[field_name]):
                    clean[field_name] = entry[field_name]
                else:
                    invalid.append(
                        f"{field_name!r} must be a non-negative integer"
                    )
        if "wall_seconds" in entry:
            if _is_finite_non_negative_number(entry["wall_seconds"]):
                clean["wall_seconds"] = entry["wall_seconds"]
            else:
                invalid.append(
                    "'wall_seconds' must be a finite non-negative number"
                )
        if invalid:
            problems.append(f"{label}: " + "; ".join(invalid))
            continue
        cleaned[raw_key] = clean
    return cleaned, problems


def expected_evidence_from_query(
    packet: object,
) -> dict[str, tuple[list[str], int]]:
    """Return each dimension batch's emitted evidence list and truncated tail.

    A dimension batch is one whose ``dimensions`` is exactly a single-element
    list (the sweep batch never matches). The list is the packet's capped
    ``evidence_files`` copied verbatim; the integer is
    ``evidence_files_truncated`` (0 when absent) so the importer can persist
    ``files_expected = len(list) + truncated``. A collector error, a legacy
    batch with no evidence keys, or a corrupt non-string list leaves the
    dimension absent: the caller records an empty list and
    ``files_expected: None`` (unknown), never a fabricated zero.
    """
    if not isinstance(packet, dict):
        return {}
    batches = packet.get("investigation_batches")
    if not isinstance(batches, list):
        return {}

    expected: dict[str, tuple[list[str], int]] = {}
    for batch in batches:
        if not isinstance(batch, dict):
            continue
        dimensions = batch.get("dimensions")
        if (
            not isinstance(dimensions, list)
            or len(dimensions) != 1
            or not isinstance(dimensions[0], str)
        ):
            continue
        dimension = normalize_dimension_name(dimensions[0])
        if not dimension:
            continue
        if "evidence_collector_error" in batch:
            continue
        evidence_files = batch.get("evidence_files")
        if not isinstance(evidence_files, list):
            continue
        if any(not isinstance(path, str) for path in evidence_files):
            continue
        truncated = batch.get("evidence_files_truncated")
        extra = (
            truncated
            if isinstance(truncated, int)
            and not isinstance(truncated, bool)
            and truncated > 0
            else 0
        )
        expected[dimension] = (list(evidence_files), extra)
    return expected


def _coerce_expected_evidence(
    expected: object,
) -> tuple[list[str], int | None]:
    """Return the persisted expected list and its total, or unknown (``[], None``)."""
    if (
        isinstance(expected, tuple)
        and len(expected) == 2
        and isinstance(expected[0], list)
        and all(isinstance(path, str) for path in expected[0])
        and _is_non_negative_int(expected[1])
    ):
        files = list(expected[0])
        return files, len(files) + expected[1]
    return [], None


def persist_coverage_and_usage(
    state: dict[str, Any],
    coverage: Mapping[str, Mapping[str, Any]],
    usage: Mapping[str, Mapping[str, Any]],
    expected_evidence: Mapping[str, tuple[list[str], int]],
    *,
    utc_now_fn: Callable[[], str],
) -> None:
    """Write validated coverage/usage into a state document in place.

    Runs inside the caller's import transaction, so coverage never persists
    without the review that reported it. Entries are overwritten per dimension
    and per batch key (latest import wins); dimensions and keys absent from
    this import are preserved. An empty import writes nothing at all.

    ``expected_evidence`` carries the packet's emitted list per dimension, so
    the persisted entry stays self-contained: ``expected_evidence_files`` is a
    copy of that list and ``files_expected`` its length plus the truncated
    tail. A dimension absent from the mapping records ``[]`` with a null
    ``files_expected`` (unknown), never a fabricated zero.
    """
    if not coverage and not usage:
        return

    imported_at = utc_now_fn()
    raw_scan_count = state.get("scan_count", 0)
    scan_count = (
        raw_scan_count
        if isinstance(raw_scan_count, int)
        and not isinstance(raw_scan_count, bool)
        and raw_scan_count >= 0
        else 0
    )

    if coverage:
        coverage_store = state.get("dimension_coverage")
        if not isinstance(coverage_store, dict):
            coverage_store = {}
            state["dimension_coverage"] = coverage_store
        for dimension, entry in coverage.items():
            files_read = entry.get("files_read")
            if not isinstance(files_read, list):
                continue
            expected_files, files_expected = _coerce_expected_evidence(
                expected_evidence.get(dimension)
            )
            coverage_store[dimension] = {
                "files_read": list(files_read),
                "expected_evidence_files": expected_files,
                "files_expected": files_expected,
                "self_reported": True,
                "imported_at": imported_at,
                "reviewed_scan_count": scan_count,
            }

    if usage:
        usage_store = state.get("runner_usage")
        if not isinstance(usage_store, dict):
            usage_store = {}
            state["runner_usage"] = usage_store
        for batch_key, entry in usage.items():
            usage_store[batch_key] = {**entry, "imported_at": imported_at}


__all__ = [
    "expected_evidence_from_query",
    "persist_coverage_and_usage",
    "validate_dimension_coverage",
    "validate_runner_usage",
]
