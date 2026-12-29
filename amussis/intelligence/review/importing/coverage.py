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

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, NamedTuple

from amussis.intelligence.review.importing.coverage_helpers import (
    _clean_runner_entry,
    _contained_absolute_identity,
    _coverage_store,
    _normalized_scan_count,
    _supplied_packet_identity,
    _usage_store,
    _validate_dimension_files,
    _validate_dimension_key,
    _verify_packet_hmac,
)
from amussis.intelligence.review.importing.evidence_fanout import (
    _is_non_negative_int,
    _join_expected_dimension,
    _normalize_file_entry,
    _packet_evidence_pairs,
)
from amussis.intelligence.review.importing.packet_read import (
    parse_retained_packet as _parse_retained_packet,
    read_sha256_matched_bytes as _read_sha256_matched_bytes,
)
from amussis.intelligence.review.runtime.paths import review_packet_dir

_DIMENSION_COVERAGE_SHAPE_ERROR = "dimension_coverage must be an object when provided"
_RUNNER_USAGE_SHAPE_ERROR = "runner_usage must be an object when provided"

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

    ``packet_binding`` records how strongly the join was bound:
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
        relative = _contained_absolute_identity(candidate, root)
        if relative is None:
            return None
    else:
        relative = file_path
    normalized, _reason = _normalize_file_entry(relative, project_root=root)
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
        canonical, problem = _validate_dimension_key(
            raw_dimension, seen_dimensions, valid_dimensions
        )
        if problem is not None:
            problems.append(problem)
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
        files, file_problems = _validate_dimension_files(raw_files, label, root)
        problems.extend(file_problems)
        cleaned[canonical] = {"files_read": files}
    return cleaned, problems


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
        clean = _clean_runner_entry(
            entry, label, problems, max_model_chars=_MAX_RUNNER_MODEL_CHARS
        )
        if clean is not None:
            cleaned[raw_key] = clean
    return cleaned, problems


def expected_evidence_from_packet(
    packet: object,
    *,
    project_root: Path | str,
) -> ExpectedEvidenceExtraction:
    """Return validated evidence lists/tails keyed by dimension.

    Both packet shapes join: legacy single-dimension batches and merged
    family batches (fanned out per dimension, never keyed by family). The
    full sweep never matches. See ``_join_expected_dimension`` for the
    containment contract: one unsafe entry drops only its own dimension.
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
        for dimension, files, truncated, source, trunc_label in _packet_evidence_pairs(
            batch
        ):
            _join_expected_dimension(
                expected,
                warnings,
                dimension,
                files,
                truncated,
                root=root,
                source_label=source,
                truncated_label=trunc_label,
            )
    return ExpectedEvidenceExtraction(evidence=expected, warnings=warnings)


def _load_bound_packet(
    directory: Path, supplied_sha: str
) -> tuple[bytes, dict] | ExpectedEvidenceExtraction:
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
    return packet_bytes, packet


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
    loaded = _load_bound_packet(directory, supplied_sha)
    if isinstance(loaded, ExpectedEvidenceExtraction):
        return loaded
    packet_bytes, packet = loaded

    binding = "sha_only"
    if supplied_hmac is not None:
        hmac_failure = _verify_packet_hmac(packet_bytes, supplied_hmac, anchor_key)
        if hmac_failure is not None:
            return ExpectedEvidenceExtraction.empty([hmac_failure])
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


class _CoveragePersistenceContext(NamedTuple):
    expected_evidence: Mapping[str, tuple[list[str], int]]
    packet_binding: str
    scan_count: int
    imported_at: str
    coverage_store: dict[str, Any]


def _persisted_coverage_entry(
    dimension: str,
    files_read: list[Any],
    context: _CoveragePersistenceContext,
) -> dict[str, Any]:
    expected_files, files_expected = _coerce_expected_evidence(
        context.expected_evidence.get(dimension)
    )
    if files_expected is None:
        preserved = _known_expected_evidence(context.coverage_store.get(dimension))
        if preserved is not None:
            expected_files, files_expected = preserved
    # A preserved legacy expectation was not bound by
    # this import's packet join, so it records "none" honestly.
    entry_binding = context.packet_binding
    if (
        files_expected is not None
        and context.expected_evidence.get(dimension) is None
    ):
        entry_binding = "none"
    persisted: dict[str, Any] = {
        "files_read": list(files_read),
        "expected_evidence_files": expected_files,
        "files_expected": files_expected,
        "self_reported": True,
        "imported_at": context.imported_at,
        "reviewed_scan_count": context.scan_count,
    }
    # An unbound join ("none") is the historical default
    # and stays absent so legacy entry shapes are unchanged; a
    # real binding (hmac/sha_only) is always recorded.
    if entry_binding != "none":
        persisted["packet_binding"] = entry_binding
    return persisted


def _write_coverage(
    state: dict[str, Any],
    coverage: Mapping[str, Mapping[str, Any]],
    expected_evidence: Mapping[str, tuple[list[str], int]],
    *,
    packet_binding: str,
    scan_count: int,
    imported_at: str,
) -> None:
    coverage_store = _coverage_store(state)
    context = _CoveragePersistenceContext(
        expected_evidence=expected_evidence,
        packet_binding=packet_binding,
        scan_count=scan_count,
        imported_at=imported_at,
        coverage_store=coverage_store,
    )
    for dimension, entry in coverage.items():
        files_read = entry.get("files_read")
        if not isinstance(files_read, list):
            continue
        coverage_store[dimension] = _persisted_coverage_entry(
            dimension, files_read, context
        )


def _write_usage(
    state: dict[str, Any],
    usage: Mapping[str, Mapping[str, Any]],
    imported_at: str,
) -> None:
    usage_store = _usage_store(state)
    for batch_key, entry in usage.items():
        usage_store[batch_key] = {**entry, "imported_at": imported_at}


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
    scan_count = _normalized_scan_count(state.get("scan_count", 0))
    if coverage:
        _write_coverage(
            state, coverage, expected_evidence,
            packet_binding=packet_binding,
            scan_count=scan_count,
            imported_at=imported_at,
        )
    if usage:
        _write_usage(state, usage, imported_at)


__all__ = [
    "ExpectedEvidenceExtraction",
    "bind_expected_evidence_to_reviewed_packet",
    "expected_evidence_from_packet",
    "persist_coverage_and_usage",
    "validate_dimension_coverage",
    "validate_runner_usage",
]
