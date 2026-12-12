"""Validation and persistence for reviewer-reported dimension coverage.

The reviewer reports, per dimension, which files it read and how much a batch
cost. That data is untrusted input until it passes this boundary: a path is
kept only when it is project-relative and resolves inside the project root
(symlink escapes fail closed), and only for a dimension the language scores.
There is deliberately no existence check and no file read -- the engine shows
these paths, it does not use them, so containment is the entire safety
property. What happens next depends on whose spelling it is: a reviewer's
``files_read`` are canonicalized to the resolved project-relative POSIX
identity, so a symlink alias (``src/link.py`` for ``src/real.py``) and a
doubled separator (``src//real.py``) measure as the single physical file they
name in the filesystem as it exists at review time. A packet's frozen
``evidence_files`` instead keep their lexically normalized spelling --
resolution proves containment but is never persisted -- because the
expectation was written at prepare time and must not drift when the
filesystem changes underneath it.

Expected evidence is joined from the *retained* blind packet the reviewer
names, never from the mutable ``query.json`` render artifact. Prepare writes
each run's blind packet as an immutable stamped file under
``.amussis/review_packets``; the supplied SHA-256 is a content address over
those exact bytes, so any number of in-flight packets coexist and every later
command that rewrites ``query.json`` (status, scan, next, even this import's
own outcome) is irrelevant to the join. Persistence happens inside the
caller's existing state transaction, and the packet's evidence list is copied
into the state entry so coverage display never re-reads packet artifacts.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import math
import re
from collections.abc import Callable, Mapping
from typing import TypeGuard
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple

from amussis.intelligence.review.dimensions import normalize_dimension_name
from amussis.intelligence.review.runtime.paths import review_packet_dir

_WINDOWS_DRIVE_PATTERN = re.compile(r"^[A-Za-z]:")

_DIMENSION_COVERAGE_SHAPE_ERROR = "dimension_coverage must be an object when provided"
_RUNNER_USAGE_SHAPE_ERROR = "runner_usage must be an object when provided"

_SHA256_HEX_PATTERN = re.compile(r"^[0-9a-fA-F]{64}$")

_MAX_RUNNER_MODEL_CHARS = 256


class ExpectedEvidenceExtraction(NamedTuple):
    """Expected evidence joined from a packet, plus honest degradation warnings.

    ``identity_failed`` is set only when the payload *supplied* a packet
    identity that is malformed/ambiguous or names no retained packet: the
    declared binding is broken, so ``--validate-import`` refuses instead of
    blessing the payload. Other supplied-but-unverifiable cases (matched
    bytes unreadable as packet JSON, HMAC unverifiable or mismatching, an
    unresolvable project root) degrade to unknown with a warning, and a
    genuinely absent identity stays silent unknown.

    ``packet_binding`` (SEC-S5) records how strongly the join was bound:
    ``"hmac"`` when a supplied HMAC verified over the matched bytes,
    ``"sha_only"`` when content matched without authentication, ``"none"``
    when no packet joined (or a preserved legacy expectation was kept).
    """

    evidence: dict[str, tuple[list[str], int]]
    warnings: list[str]
    identity_failed: bool = False
    packet_binding: str = "none"

    @classmethod
    def empty(
        cls,
        warnings: list[str] | None = None,
        *,
        identity_failed: bool = False,
        packet_binding: str = "none",
    ) -> "ExpectedEvidenceExtraction":
        return cls(
            evidence={},
            warnings=list(warnings or []),
            identity_failed=identity_failed,
            packet_binding=packet_binding,
        )


def _resolved_project_root(project_root: Path | str) -> Path | None:
    try:
        return Path(project_root).resolve()
    except (OSError, RuntimeError, ValueError):
        return None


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
    if resolved == project_root:
        return None, "resolves to the project root itself"
    if resolve_aliases:
        return resolved.relative_to(project_root).as_posix(), None
    # Dot segments are already refused and absolutes never reach here, so the
    # pure-path collapse is exactly the duplicate-separator normalization --
    # no component is resolved through the filesystem.
    return PurePosixPath(text).as_posix(), None


def _contained_file_identity(
    file_path: object,
    *,
    project_root: Path,
) -> tuple[Path, str] | None:
    """Return ``(resolved_root, normalized_identity)`` for a contained path.

    Relative spellings go through ``_normalize_file_entry`` (relative, no
    dot segments, resolved inside the root). An absolute spelling is
    accepted only when it resolves inside the root -- the per-file import
    legitimately keys issues/cache entries by absolute in-project paths --
    and is then checked by the same helper in relative form. Anything else
    (including a non-string) returns ``None``: callers must never hash or
    store outside-project paths.
    """
    if not isinstance(file_path, str):
        return None
    root = _resolved_project_root(project_root)
    if root is None:
        return None
    candidate = Path(file_path)
    if candidate.is_absolute():
        try:
            resolved = candidate.resolve()
        except (OSError, RuntimeError, ValueError):
            return None
        if not resolved.is_relative_to(root):
            return None
        relative = resolved.relative_to(root).as_posix()
        if not relative or relative == ".":
            return None
        normalized, _reason = _normalize_file_entry(relative, project_root=root)
    else:
        normalized, _reason = _normalize_file_entry(file_path, project_root=root)
    if normalized is None or normalized in {"", "."}:
        return None
    return root, normalized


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


def _is_non_negative_int(value: object) -> TypeGuard[int]:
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
                model = entry["model"]
                if len(model) > _MAX_RUNNER_MODEL_CHARS:
                    problems.append(
                        f"{label}.model exceeds {_MAX_RUNNER_MODEL_CHARS} "
                        f"characters (got {len(model)}); "
                        f"truncated to {_MAX_RUNNER_MODEL_CHARS}"
                    )
                    model = model[:_MAX_RUNNER_MODEL_CHARS]
                clean["model"] = model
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


_BLIND_PACKET_GLOB = "review_packet_blind_*.json"


def _read_sha256_matched_bytes(packet_dir: Path, supplied_sha: str) -> bytes | None:
    """Return the retained blind-packet bytes whose SHA-256 is *supplied_sha*.

    The stamped filename is only a hint; identity is the content itself. Every
    ``review_packet_blind_*.json`` in the directory is hashed, so a reviewer
    can never be joined against a packet merely because it is newest, and no
    payload- or artifact-supplied path is ever consulted. Files that vanish
    or cannot be read mid-scan simply do not match. Multiple matches are
    byte-identical by construction (a hash is a content address), so the
    first one is every match.  Newest stamps scan first because an import
    almost always names a recent packet; ordering never affects the result.
    """
    try:
        candidates = sorted(packet_dir.glob(_BLIND_PACKET_GLOB), reverse=True)
    except OSError:
        return None
    for candidate in candidates:
        try:
            if not candidate.is_file():
                continue
            data = candidate.read_bytes()
        except OSError:
            continue
        if hashlib.sha256(data).hexdigest() == supplied_sha:
            return data
    return None


def _parse_retained_packet(data: bytes) -> dict | None:
    """Parse matched blind-packet bytes back into the packet payload."""
    try:
        payload = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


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


def expected_evidence_from_packet(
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
    persisted -- resolution is used *only* for that containment proof. The
    persisted identity is the packet's own lexically normalized spelling
    (separators collapsed, aliases unfollowed), never a re-resolution against
    the import-time filesystem: the expectation was frozen at prepare time,
    and a symlink retargeted afterwards must not drag it onto whatever the
    reviewer happened to read. If any entry in one dimension's list is
    unsafe -- including one whose target now escapes the project -- only that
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
                normalized, reason = _normalize_file_entry(
                    raw_file, project_root=root, resolve_aliases=False
                )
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
    import_payload: object,
    *,
    project_root: Path | str,
    anchor_key: bytes | None = None,
    packet_dir: Path | None = None,
) -> ExpectedEvidenceExtraction:
    """Join expected evidence only when the payload names a retained packet.

    The supplied SHA-256 is a content address, not a claim compared against
    whichever packet is newest: the join reads the immutable stamped blind
    packet under ``.amussis/review_packets`` whose bytes hash to exactly that
    value. A packet a later prepare has superseded in ``query.json`` still
    joins -- correctly, because the measurement then describes the exact
    packet the reviewer read instead of silently switching to a newer one.
    Identity that was supplied but is malformed or conflicting, or that
    names no retained packet, is a binding failure (``identity_failed``):
    two conflicting valid values never cancel each other into a silent pass,
    and ``--validate-import`` refuses rather than blessing the payload.
    Other failures to join -- matched bytes that are not readable packet
    JSON, an unresolvable project root -- degrade to an empty join
    (``files_expected: null`` downstream) with an explicit warning. Absent
    identity stays silent unknown: coverage is optional and its absence is
    not a defect.

    When an HMAC is supplied it is *recomputed* over the matched packet
    bytes with the operator anchor key -- no mutable artifact's recorded
    digest is consulted, so the comparison proves the bytes are the ones a
    keyed prepare produced. An unverifiable or mismatching HMAC degrades to
    the same honest unknown.
    """
    supplied_sha, supplied_hmac, identity_problem = _supplied_packet_identity(
        import_payload
    )
    if identity_problem:
        return ExpectedEvidenceExtraction.empty(
            [
                "reviewed packet identity is malformed or ambiguous; "
                "recording coverage expectations as unknown"
            ],
            identity_failed=True,
        )
    if supplied_sha is None:
        return ExpectedEvidenceExtraction.empty()

    root = _resolved_project_root(project_root)
    if root is None:
        return ExpectedEvidenceExtraction.empty(
            [
                "expected evidence could not be validated: project root is "
                "unresolvable; recording coverage expectations as unknown"
            ]
        )
    directory = (
        packet_dir
        if packet_dir is not None
        else review_packet_dir(project_root_override=root)
    )
    packet_bytes = _read_sha256_matched_bytes(directory, supplied_sha)
    if packet_bytes is None:
        return ExpectedEvidenceExtraction.empty(
            [
                "reviewed packet identity does not match any retained prepared "
                "packet; recording coverage expectations as unknown"
            ],
            identity_failed=True,
        )
    packet = _parse_retained_packet(packet_bytes)
    if packet is None:
        return ExpectedEvidenceExtraction.empty(
            [
                "the matched retained packet is not readable packet JSON; "
                "recording coverage expectations as unknown"
            ]
        )

    binding = "sha_only"
    if supplied_hmac is not None:
        if anchor_key is None:
            return ExpectedEvidenceExtraction.empty(
                [
                    "reviewed packet HMAC cannot be verified because the "
                    "operator anchor key (AMUSSIS_REVIEW_ANCHOR_KEY) is unset "
                    "or too short; recording coverage expectations as unknown"
                ]
            )
        computed = hmac.new(anchor_key, packet_bytes, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(computed, supplied_hmac):
            return ExpectedEvidenceExtraction.empty(
                [
                    "reviewed packet HMAC does not match the prepared packet "
                    "it names; recording coverage expectations as unknown"
                ]
            )
        binding = "hmac"

    joined = expected_evidence_from_packet(packet, project_root=root)
    return ExpectedEvidenceExtraction(
        evidence=joined.evidence,
        warnings=joined.warnings,
        identity_failed=joined.identity_failed,
        packet_binding=binding,
    )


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


def _known_expected_evidence(entry: object) -> tuple[list[str], int] | None:
    """Return a persisted entry's known expectation, or ``None`` if unknown.

    Known means a non-negative integer ``files_expected`` -- zero included:
    a joined empty packet is knowledge, distinct from the null unknown.
    Legacy entries may carry the count without the persisted list; the count
    still counts as known and is preserved with an empty list.
    """
    if not isinstance(entry, Mapping):
        return None
    total = entry.get("files_expected")
    if not _is_non_negative_int(total):
        return None
    files = entry.get("expected_evidence_files")
    if isinstance(files, list) and all(isinstance(path, str) for path in files):
        return list(files), total
    return [], total


def persist_coverage_and_usage(
    state: dict[str, Any],
    coverage: Mapping[str, Mapping[str, Any]],
    usage: Mapping[str, Mapping[str, Any]],
    expected_evidence: Mapping[str, tuple[list[str], int]],
    *,
    utc_now_fn: Callable[[], str],
    packet_binding: str = "none",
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
    ``files_expected`` (unknown), never a fabricated zero -- unless the
    dimension already has a known expectation persisted, which an unknown
    join never downgrades: the new ``files_read`` and timestamps still land,
    but the measured expectation survives a stray bogus-SHA or
    identity-free re-import.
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
            if files_expected is None:
                preserved = _known_expected_evidence(
                    coverage_store.get(dimension)
                )
                if preserved is not None:
                    expected_files, files_expected = preserved
            # SEC-S5: a preserved legacy expectation was not bound by
            # this import's packet join, so it records "none" honestly.
            entry_binding = packet_binding
            if files_expected is not None and expected_evidence.get(dimension) is None:
                entry_binding = "none"
            _persisted_entry: dict[str, Any] = {
                "files_read": list(files_read),
                "expected_evidence_files": expected_files,
                "files_expected": files_expected,
                "self_reported": True,
                "imported_at": imported_at,
                "reviewed_scan_count": scan_count,
            }
            # SEC-S5: an unbound join ("none") is the historical default
            # and stays absent so legacy entry shapes are unchanged; a
            # real binding (hmac/sha_only) is always recorded.
            if entry_binding != "none":
                _persisted_entry["packet_binding"] = entry_binding
            coverage_store[dimension] = _persisted_entry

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
    "expected_evidence_from_packet",
    "persist_coverage_and_usage",
    "validate_dimension_coverage",
    "validate_runner_usage",
]
