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
from typing import Any, NamedTuple

from amussis.intelligence.review.dimensions import normalize_dimension_name

_WINDOWS_DRIVE_PATTERN = re.compile(r"^[A-Za-z]:")

_DIMENSION_COVERAGE_SHAPE_ERROR = "dimension_coverage must be an object when provided"
_RUNNER_USAGE_SHAPE_ERROR = "runner_usage must be an object when provided"

_SHA256_HEX_PATTERN = re.compile(r"^[0-9a-fA-F]{64}$")


class ExpectedEvidenceExtraction(NamedTuple):
    """Expected evidence joined from a packet, plus honest degradation warnings."""

    evidence: dict[str, tuple[list[str], int]]
    warnings: list[str]

    @classmethod
    def empty(cls, warnings: list[str] | None = None) -> "ExpectedEvidenceExtraction":
        return cls(evidence={}, warnings=list(warnings or []))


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
        seen_dimensions.add(canonical)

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


def _hex64(value: object) -> str | None:
    """Normalize one SHA-256/HMAC hex value, or reject it as malformed."""
    if not isinstance(value, str) or not _SHA256_HEX_PATTERN.fullmatch(value):
        return None
    return value.lower()


def packet_identity_from_query(packet: object) -> tuple[str | None, str | None]:
    """Return the current query packet's declared blind SHA-256 and HMAC.

    The query artifact is tool-written local state; the import payload is not.
    This helper only normalizes the artifact's identity fields. Callers compare
    them with the identity the reviewer supplied and treat absence or mismatch
    as unknown rather than proof.
    """
    if not isinstance(packet, dict):
        return None, None
    return (
        _hex64(packet.get("blind_packet_sha256")),
        _hex64(packet.get("blind_packet_hmac")),
    )


def _supplied_packet_identity(
    import_payload: object,
) -> tuple[str | None, str | None, bool]:
    """Extract reviewer-supplied packet identity and whether it is ambiguous.

    Trusted provenance already names the blind packet it used. The explicit
    ``reviewed_packet`` object gives issues-only harnesses the same binding
    without pretending that the identity is assessment provenance. Reusing the
    same ``packet_sha256``/``packet_hmac`` key names keeps one identity shape;
    both blocks may be present only when they agree.
    """
    if not isinstance(import_payload, Mapping):
        return None, None, False
    sha_values: list[str] = []
    hmac_values: list[str] = []
    malformed = False
    for block_name in ("reviewed_packet", "provenance"):
        block = import_payload.get(block_name)
        if not isinstance(block, Mapping):
            continue
        if "packet_sha256" in block:
            sha = _hex64(block.get("packet_sha256"))
            if sha is None:
                malformed = True
            elif sha not in sha_values:
                sha_values.append(sha)
        if "packet_hmac" in block:
            packet_hmac = _hex64(block.get("packet_hmac"))
            if packet_hmac is None:
                malformed = True
            elif packet_hmac not in hmac_values:
                hmac_values.append(packet_hmac)

    ambiguous = len(sha_values) > 1 or len(hmac_values) > 1
    sha = sha_values[0] if len(sha_values) == 1 else None
    packet_hmac = hmac_values[0] if len(hmac_values) == 1 else None
    return sha, packet_hmac, malformed or ambiguous


def expected_evidence_from_query(
    packet: object,
    *,
    project_root: Path | str,
) -> ExpectedEvidenceExtraction:
    """Return validated evidence lists/tails from single-dimension batches.

    A dimension batch is one whose ``dimensions`` is exactly a single-element
    list (the sweep batch never matches). Packet evidence is trusted pipeline
    data, but a legacy, corrupt, or pre-fix packet can still carry unsafe
    spellings. Each list therefore passes the same project-relative resolved
    containment contract as reviewer-supplied ``files_read`` before it is
    persisted. If any entry in one dimension's list is unsafe, only that
    dimension's join is dropped to unknown and a warning is disclosed; other
    dimensions keep their valid evidence.
    """
    root = _resolved_project_root(project_root)
    if root is None:
        return ExpectedEvidenceExtraction.empty(
            [
                "expected evidence could not be validated: project root is "
                "unresolvable; recording coverage expectations as unknown"
            ]
        )
    if not isinstance(packet, dict):
        return ExpectedEvidenceExtraction.empty()
    batches = packet.get("investigation_batches")
    if not isinstance(batches, list):
        return ExpectedEvidenceExtraction.empty()

    expected: dict[str, tuple[list[str], int]] = {}
    warnings: list[str] = []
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

        invalid_reason: str | None = None
        truncated = batch.get("evidence_files_truncated", 0)
        if not _is_non_negative_int(truncated):
            invalid_reason = (
                "evidence_files_truncated must be a non-negative integer: "
                f"{truncated!r}"
            )
            extra = 0
        else:
            extra = truncated

        files: list[str] = []
        seen_files: set[str] = set()
        if invalid_reason is None:
            for index, raw_file in enumerate(evidence_files):
                normalized, reason = _normalize_file_entry(raw_file, project_root=root)
                if normalized is None:
                    invalid_reason = (
                        f"evidence_files[{index}] {reason}: {raw_file!r}"
                    )
                    break
                if normalized in seen_files:
                    continue
                seen_files.add(normalized)
                files.append(normalized)

        if invalid_reason is not None:
            warnings.append(
                f"expected evidence for dimension {dimension!r} was dropped: "
                f"{invalid_reason}; recording its coverage expectation as unknown"
            )
            continue
        expected[dimension] = (files, extra)
    return ExpectedEvidenceExtraction(evidence=expected, warnings=warnings)


def bind_expected_evidence_to_reviewed_packet(
    packet: object,
    import_payload: object,
    *,
    current_packet_sha256: str | None,
    current_packet_hmac: str | None = None,
    project_root: Path | str,
) -> ExpectedEvidenceExtraction:
    """Join expected evidence only when payload and query name the same packet.

    A hash in the payload is not proof by itself: it is only a binding. It must
    equal the identity of the current prepared packet, and when an HMAC is
    supplied it must agree with the current packet HMAC as well. Absence,
    malformed or conflicting identity, and stale-packet mismatch all degrade
    to an empty join (``files_expected: null`` downstream), never to a false
    measurement against whichever packet happens to be latest.
    """
    supplied_sha, supplied_hmac, identity_problem = _supplied_packet_identity(
        import_payload
    )
    if supplied_sha is None:
        warnings = (
            [
                "reviewed packet identity is malformed or ambiguous; "
                "recording coverage expectations as unknown"
            ]
            if identity_problem
            else []
        )
        return ExpectedEvidenceExtraction.empty(warnings)

    current_sha = _hex64(current_packet_sha256)
    if current_sha is None or supplied_sha != current_sha:
        return ExpectedEvidenceExtraction.empty(
            [
                "reviewed packet identity does not match the current prepared "
                "packet; recording coverage expectations as unknown"
            ]
        )

    if supplied_hmac is not None:
        current_hmac = _hex64(current_packet_hmac)
        if current_hmac is None or supplied_hmac != current_hmac:
            return ExpectedEvidenceExtraction.empty(
                [
                    "reviewed packet HMAC does not match the current prepared "
                    "packet; recording coverage expectations as unknown"
                ]
            )

    return expected_evidence_from_query(packet, project_root=project_root)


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
    "ExpectedEvidenceExtraction",
    "bind_expected_evidence_to_reviewed_packet",
    "expected_evidence_from_query",
    "packet_identity_from_query",
    "persist_coverage_and_usage",
    "validate_dimension_coverage",
    "validate_runner_usage",
]
