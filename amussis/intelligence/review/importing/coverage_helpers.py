"""Validation and state-store helpers for review importing coverage."""

from __future__ import annotations

import hashlib
import hmac
import math
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from amussis.intelligence.review.dimensions import normalize_dimension_name
from amussis.intelligence.review.importing.evidence_fanout import (
    _is_non_negative_int,
    _normalize_file_entry,
)

_SHA256_HEX_PATTERN = re.compile(r"^[0-9a-fA-F]{64}$")


def _contained_absolute_identity(candidate: Path, root: Path) -> str | None:
    try:
        resolved = candidate.resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    if not resolved.is_relative_to(root):
        return None
    relative = resolved.relative_to(root).as_posix()
    if not relative or relative == ".":
        return None
    return relative


def _validate_dimension_key(
    raw_dimension: object,
    seen_dimensions: set[str],
    valid_dimensions: set[str] | frozenset[str],
) -> tuple[str, str | None]:
    label = f"dimension_coverage[{raw_dimension!r}]"
    canonical = (
        normalize_dimension_name(raw_dimension)
        if isinstance(raw_dimension, str)
        else ""
    )
    if not canonical:
        return "", f"{label}: dimension name is empty or unusable"
    if canonical in seen_dimensions:
        return "", (
            f"dimension_coverage contains multiple spellings for "
            f"{canonical!r} (duplicate {raw_dimension!r}); keep exactly one "
            "spelling so one import cannot silently overwrite another"
        )
    if valid_dimensions and canonical not in valid_dimensions:
        valid_rendered = ", ".join(sorted(valid_dimensions))
        return "", (
            f"{label}: {canonical!r} is not a dimension this language "
            f"scores; valid dimensions: {valid_rendered}"
        )
    return canonical, None


def _validate_dimension_files(
    raw_files: list[object], label: str, root: Path
) -> tuple[list[str], list[str]]:
    files: list[str] = []
    seen_files: set[str] = set()
    problems: list[str] = []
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
    return files, problems


def _validate_runner_model(
    entry: Mapping[str, Any],
    label: str,
    clean: dict[str, Any],
    invalid: list[str],
    problems: list[str],
    *,
    max_model_chars: int,
) -> None:
    if "model" not in entry:
        return
    model = entry["model"]
    if not isinstance(model, str):
        invalid.append("'model' must be a string")
        return
    if len(model) > max_model_chars:
        problems.append(
            f"{label}.model exceeds {max_model_chars} "
            f"characters (got {len(model)}); "
            f"truncated to {max_model_chars}"
        )
        model = model[:max_model_chars]
    clean["model"] = model


def _validate_runner_counts(
    entry: Mapping[str, Any], clean: dict[str, Any], invalid: list[str]
) -> None:
    for field_name in ("tokens_in", "tokens_out"):
        if field_name not in entry:
            continue
        if _is_non_negative_int(entry[field_name]):
            clean[field_name] = entry[field_name]
        else:
            invalid.append(f"{field_name!r} must be a non-negative integer")


def _is_finite_non_negative_number(value: object) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return value >= 0
    if isinstance(value, float):
        return math.isfinite(value) and value >= 0
    return False


def _validate_runner_wall_seconds(
    entry: Mapping[str, Any], clean: dict[str, Any], invalid: list[str]
) -> None:
    if "wall_seconds" not in entry:
        return
    if _is_finite_non_negative_number(entry["wall_seconds"]):
        clean["wall_seconds"] = entry["wall_seconds"]
        return
    invalid.append("'wall_seconds' must be a finite non-negative number")


def _clean_runner_entry(
    entry: Mapping[str, Any],
    label: str,
    problems: list[str],
    *,
    max_model_chars: int,
) -> dict[str, Any] | None:
    clean: dict[str, Any] = {}
    invalid: list[str] = []
    _validate_runner_model(
        entry, label, clean, invalid, problems, max_model_chars=max_model_chars
    )
    _validate_runner_counts(entry, clean, invalid)
    _validate_runner_wall_seconds(entry, clean, invalid)
    if invalid:
        problems.append(f"{label}: " + "; ".join(invalid))
        return None
    return clean


def _normalized_scan_count(raw_scan_count: object) -> int:
    if (
        isinstance(raw_scan_count, int)
        and not isinstance(raw_scan_count, bool)
        and raw_scan_count >= 0
    ):
        return raw_scan_count
    return 0


def _coverage_store(state: dict[str, Any]) -> dict[str, Any]:
    coverage_store = state.get("dimension_coverage")
    if not isinstance(coverage_store, dict):
        coverage_store = {}
        state["dimension_coverage"] = coverage_store
    return coverage_store


def _usage_store(state: dict[str, Any]) -> dict[str, Any]:
    usage_store = state.get("runner_usage")
    if not isinstance(usage_store, dict):
        usage_store = {}
        state["runner_usage"] = usage_store
    return usage_store


def _hex64(value: object) -> str | None:
    """Normalize one SHA-256/HMAC hex value, or reject it as malformed."""
    if not isinstance(value, str) or not _SHA256_HEX_PATTERN.fullmatch(value):
        return None
    return value.lower()


def _collect_identity_values(
    block: Mapping[str, Any], key: str, values: list[str]
) -> bool:
    if key not in block:
        return False
    normalized = _hex64(block.get(key))
    if normalized is None:
        return True
    if normalized not in values:
        values.append(normalized)
    return False


def _collect_packet_identity(
    import_payload: Mapping[str, Any],
) -> tuple[list[str], list[str], bool]:
    sha_values: list[str] = []
    hmac_values: list[str] = []
    malformed = False
    for block_name in ("reviewed_packet", "provenance"):
        block = import_payload.get(block_name)
        if not isinstance(block, Mapping):
            continue
        if _collect_identity_values(block, "packet_sha256", sha_values):
            malformed = True
        if _collect_identity_values(block, "packet_hmac", hmac_values):
            malformed = True
    return sha_values, hmac_values, malformed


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
    sha_values, hmac_values, malformed = _collect_packet_identity(import_payload)
    ambiguous = len(sha_values) > 1 or len(hmac_values) > 1
    sha = sha_values[0] if len(sha_values) == 1 else None
    packet_hmac = hmac_values[0] if len(hmac_values) == 1 else None
    return sha, packet_hmac, malformed or ambiguous


def _verify_packet_hmac(
    packet_bytes: bytes, supplied_hmac: str, anchor_key: bytes | None
) -> str | None:
    if anchor_key is None:
        return (
            "reviewed packet HMAC cannot be verified because the "
            "operator anchor key (AMUSSIS_REVIEW_ANCHOR_KEY or `review --init-key`) "
            "is unset or too short; recording coverage expectations as unknown"
        )
    computed = hmac.new(anchor_key, packet_bytes, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(computed, supplied_hmac):
        return (
            "reviewed packet HMAC does not match the prepared packet "
            "it names; recording coverage expectations as unknown"
        )
    return None
