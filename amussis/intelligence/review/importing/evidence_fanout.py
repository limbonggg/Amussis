"""Packet-evidence extraction for import coverage binding.

Owns the containment contract for one frozen packet path and the fan-out
that joins a retained packet's evidence onto dimensions: legacy
single-dimension batches and merged family batches (per-dimension evidence
dicts) both yield expectations keyed by dimension, never by family. Kept
out of ``coverage.py`` so that grandfathered module stays within its size
ceiling; ``coverage.py`` re-exports these helpers for its existing callers.
"""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath
from typing import TypeGuard

from amussis.intelligence.review.dimensions import normalize_dimension_name

_WINDOWS_DRIVE_PATTERN = re.compile(r"^[A-Za-z]:")


def _is_non_negative_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_absolute_spelling(text: str) -> bool:
    return (
        text.startswith("/")
        or Path(text).is_absolute()
        or _WINDOWS_DRIVE_PATTERN.match(text) is not None
    )


def _normalize_file_text(value: object) -> tuple[str | None, str | None]:
    if not isinstance(value, str):
        return None, "must be a string"
    text = value.strip().replace("\\", "/")
    if not text:
        return None, "is empty"
    if _is_absolute_spelling(text):
        return None, "must be relative to the project root"
    if any(part in {".", ".."} for part in text.split("/")):
        return None, "must not contain '.' or '..' segments"
    return text, None


def _resolve_contained_path(
    text: str, project_root: Path
) -> tuple[Path | None, str | None]:
    try:
        resolved = (project_root / text).resolve()
    except (OSError, RuntimeError, ValueError):
        return None, "could not be resolved"
    if not resolved.is_relative_to(project_root):
        return None, "resolves outside the project root"
    if resolved == project_root:
        return None, "resolves to the project root itself"
    return resolved, None


def _normalize_file_entry(
    value: object,
    *,
    project_root: Path,
    resolve_aliases: bool = True,
) -> tuple[str | None, str | None]:
    """Return ``(path_identity, None)`` or ``(None, reason)`` for one entry.

    Lexical validation runs first (relative, no dot segments), then real
    resolution proves containment -- that half never changes, because a
    symlink escape must fail closed no matter whose spelling this is.

    What is returned differs by caller, because the two input classes mean
    different things:

    * ``resolve_aliases=True`` (a reviewer's ``files_read``) returns the
      *resolved* project-relative POSIX spelling. The reviewer reports what
      it physically read, in the filesystem as it exists at review time:
      ``src//real.py`` collapses to ``src/real.py`` and an in-project
      symlink names its target, so one physical file carries exactly one
      identity no matter how the reviewer spelled it.
    * ``resolve_aliases=False`` (a packet's frozen ``evidence_files``)
      returns the *lexically normalized* spelling -- separators collapsed,
      aliases unfollowed. The packet's list is a frozen expectation written
      at prepare time: re-resolving it against the import-time filesystem
      would let a later retarget (``src/real.py`` replaced by a symlink to
      ``src/other.py``) silently move the expectation onto whatever the
      reviewer happened to read, fabricating a perfect coverage ratio.
    """
    text, reason = _normalize_file_text(value)
    if text is None:
        return None, reason
    resolved, reason = _resolve_contained_path(text, project_root)
    if resolved is None:
        return None, reason
    if resolve_aliases:
        return resolved.relative_to(project_root).as_posix(), None
    # Dot segments are already refused and absolutes never reach here, so the
    # pure-path collapse is exactly the duplicate-separator normalization --
    # no component is resolved through the filesystem.
    return PurePosixPath(text).as_posix(), None


def _packet_dimensions(batch: dict) -> list[str] | None:
    dimensions = batch.get("dimensions")
    if not isinstance(dimensions, list) or not all(
        isinstance(dim, str) for dim in dimensions
    ):
        return None
    return dimensions


def _normalized_dimension_mapping(mapping: dict) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in mapping.items():
        if isinstance(key, str):
            out.setdefault(normalize_dimension_name(key), value)
    return out


def _errored_dimensions(batch: dict) -> set[str]:
    errors = batch.get("evidence_error_by_dimension")
    if not isinstance(errors, dict):
        return set()
    return {normalize_dimension_name(key) for key in errors if isinstance(key, str)}


def _merged_packet_pairs(
    batch: dict,
    dimensions: list[str],
    by_dimension: dict,
) -> list[tuple[str, list, object, str, str]]:
    errored = _errored_dimensions(batch)
    truncated_by = batch.get("evidence_truncated_by_dimension")
    truncated_pairs = _normalized_dimension_mapping(
        truncated_by if isinstance(truncated_by, dict) else {}
    )
    files_by = _normalized_dimension_mapping(by_dimension)
    pairs: list[tuple[str, list, object, str, str]] = []
    for raw_dimension in dimensions:
        dimension = normalize_dimension_name(raw_dimension)
        if not dimension or dimension in errored:
            continue
        files = files_by.get(dimension)
        if isinstance(files, list):
            pairs.append(
                (
                    dimension,
                    files,
                    truncated_pairs.get(dimension, 0),
                    f"evidence_by_dimension[{dimension!r}]",
                    "evidence_truncated_by_dimension",
                )
            )
    return pairs


def _legacy_packet_pairs(
    batch: dict, dimensions: list[str]
) -> list[tuple[str, list, object, str, str]]:
    if len(dimensions) != 1 or "evidence_collector_error" in batch:
        return []
    dimension = normalize_dimension_name(dimensions[0])
    files = batch.get("evidence_files")
    if not dimension or not isinstance(files, list):
        return []
    return [
        (
            dimension,
            files,
            batch.get("evidence_files_truncated", 0),
            "evidence_files",
            "evidence_files_truncated",
        )
    ]


def _packet_evidence_pairs(batch: dict) -> list[tuple[str, list, object, str, str]]:
    """(dimension, files, truncated, source label, truncated label) per batch.

    A merged family batch fans out by dimension over
    ``evidence_by_dimension``; a dimension in ``evidence_error_by_dimension``
    is absent (unknown), never an empty expectation, and dimensions the
    packet does not name stay unknown too. A legacy single-dimension batch
    contributes its lone dimension exactly as before. Multi-dimension
    batches without the per-dimension shape (the full sweep) give nothing.
    """
    dimensions = _packet_dimensions(batch)
    if dimensions is None:
        return []
    by_dimension = batch.get("evidence_by_dimension")
    if isinstance(by_dimension, dict):
        return _merged_packet_pairs(batch, dimensions, by_dimension)
    return _legacy_packet_pairs(batch, dimensions)


def _join_expected_dimension(
    expected: dict[str, tuple[list[str], int]],
    warnings: list[str],
    dimension: str,
    files_raw: list,
    truncated_raw: object,
    *,
    root: Path,
    source_label: str,
    truncated_label: str,
) -> None:
    """Validate one dimension's packet evidence and join it by dimension.

    Packet evidence is trusted pipeline data, but a legacy or corrupt packet
    can still carry unsafe spellings, so every entry passes the containment
    contract (resolution proves containment only; the persisted identity
    stays the packet's lexically normalized spelling). Any unsafe entry
    drops only this chunk's join with a warning: an expectation already
    joined for the dimension is kept, otherwise the dimension stays
    unknown. Repeated batches for one dimension (chunks) union their
    files and sum truncated tails instead of overwriting earlier coverage.
    """
    outcome = (
        "keeping the previously joined expectation"
        if dimension in expected
        else "recording its coverage expectation as unknown"
    )
    if not _is_non_negative_int(truncated_raw):
        warnings.append(
            f"expected evidence for dimension {dimension!r} was dropped: "
            f"{truncated_label} must be a non-negative integer: "
            f"{truncated_raw!r}; {outcome}"
        )
        return
    files: list[str] = []
    seen_files: set[str] = set()
    for index, raw_file in enumerate(files_raw):
        normalized, reason = _normalize_file_entry(
            raw_file, project_root=root, resolve_aliases=False
        )
        if normalized is None:
            warnings.append(
                f"expected evidence for dimension {dimension!r} was dropped: "
                f"{source_label}[{index}] {reason}: {raw_file!r}; {outcome}"
            )
            return
        if normalized not in seen_files:
            seen_files.add(normalized)
            files.append(normalized)
    if dimension in expected:
        previous_files, previous_extra = expected[dimension]
        known = set(previous_files)
        files = previous_files + [f for f in files if f not in known]
        truncated_raw += previous_extra
    expected[dimension] = (files, truncated_raw)
