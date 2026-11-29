"""Scope, coverage, and packet-shape helpers for review batch execution."""

from __future__ import annotations

import shlex
import sys

from amussis.base.exception_sets import (
    CommandError,
    PacketValidationError,
    UsageError,
)
from amussis.base.output.terminal import format_name_list, safe_display
from amussis.intelligence.review.dimensions import normalize_dimension_name
from amussis.intelligence.review.dimensions.data import (
    scored_dimensions_for_lang as _canonical_scored_dimensions_for_lang,
)
from amussis.intelligence.review.feedback_contract import (
    LEGACY_REVIEW_QUALITY_HIGH_SCORE_MISSING_ISSUES_KEY,
    REVIEW_QUALITY_HIGH_SCORE_MISSING_ISSUES_KEY,
    TRUSTED_IMPORT_COVERAGE_OVERRIDE_FLAG,
)

_SUPPORTED_RUNNERS = {"codex", "opencode", "rovodev"}


def validate_runner(runner: str, *, colorize_fn) -> None:
    """Validate review batch runner."""
    if runner in _SUPPORTED_RUNNERS:
        return
    supported = ", ".join(sorted(_SUPPORTED_RUNNERS))
    raise CommandError(
        f"Error: unsupported runner '{runner}' (supported: {supported})", exit_code=2
    )


def require_batches(
    packet: dict,
    *,
    colorize_fn,
    suggested_prepare_cmd: str | None = None,
) -> list[dict]:
    """Return investigation batches or exit with a clear error."""
    batches = packet.get("investigation_batches", [])
    if isinstance(batches, list) and batches:
        return batches
    if isinstance(suggested_prepare_cmd, str) and suggested_prepare_cmd.strip():
        print(
            colorize_fn(
                f"  Regenerate review context first: `{suggested_prepare_cmd}`",
                "yellow",
            ),
            file=sys.stderr,
        )
    print(
        colorize_fn(
            "  Happy path: `amussis review --prepare` then follow your runner's review workflow.",
            "dim",
        ),
        file=sys.stderr,
    )
    raise PacketValidationError("Error: packet has no investigation_batches.")


def print_review_quality(quality: object, *, colorize_fn) -> None:
    """Render merged review quality summary when present."""
    if not isinstance(quality, dict):
        return
    coverage = quality.get("dimension_coverage")
    density = quality.get("evidence_density")
    high_missing_issue_note = quality.get(
        REVIEW_QUALITY_HIGH_SCORE_MISSING_ISSUES_KEY
    )
    if not isinstance(high_missing_issue_note, int | float):
        high_missing_issue_note = quality.get(
            LEGACY_REVIEW_QUALITY_HIGH_SCORE_MISSING_ISSUES_KEY
        )
    if not isinstance(coverage, int | float) or not isinstance(density, int | float):
        return
    print(
        colorize_fn(
            "  Review quality: "
            f"dimension coverage {float(coverage):.2f} (mean of batch values), "
            f"evidence density {float(density):.2f} (mean of batch values), "
            f"high-score-missing-issue-note {int(high_missing_issue_note or 0)} (total)"
            "",
            "dim",
        )
    )


def _normalize_reviewed_file(value: object) -> str | None:
    """Normalize one batch file reference into a review-cache key."""
    if not isinstance(value, str):
        return None
    path = value.strip().replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    if not path or path in {".", ".."} or path.endswith("/"):
        return None
    return path

def _batch_reviewed_file_candidates(batch: dict[str, object]) -> list[object]:
    """Return the file references one batch genuinely puts in front of a reviewer.

    ``files_to_read`` is the per-batch read list (still present in packets
    prepared before batches became dimension-only). ``concern_signals`` names
    mechanical concerns the batch must adjudicate, so every named file is part
    of this run's review scope. Historical issue focus is deliberately excluded:
    those files were reviewed in an earlier run, not this one.
    """
    candidates: list[object] = []
    files_to_read = batch.get("files_to_read")
    if isinstance(files_to_read, list):
        candidates.extend(files_to_read)
    signals = batch.get("concern_signals")
    if isinstance(signals, list):
        candidates.extend(
            signal.get("file") for signal in signals if isinstance(signal, dict)
        )
    return candidates

def collect_reviewed_files_from_batches(
    *,
    batches: list[dict[str, object]],
    selected_indexes: list[int],
) -> list[str]:
    """Collect normalized file paths the selected batches put in review scope.

    Reviewer agents explore the codebase freely, so this is a lower bound on the
    files they examined, not a claim about every file they opened. It reports
    only files the packet itself names for the selected batches.
    """
    collected: list[str] = []
    seen: set[str] = set()
    for index in selected_indexes:
        if type(index) is not int or not 0 <= index < len(batches):
            continue
        batch = batches[index]
        if not isinstance(batch, dict):
            continue
        for candidate in _batch_reviewed_file_candidates(batch):
            normalized = _normalize_reviewed_file(candidate)
            if normalized is None or normalized in seen:
                continue
            seen.add(normalized)
            collected.append(normalized)
    return collected

def normalize_dimension_list(raw: object) -> list[str]:
    """Normalize dimension collections to a stable, de-duplicated list."""
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            continue
        dim = item.strip()
        if not dim or dim in seen:
            continue
        seen.add(dim)
        out.append(dim)
    return out


def selected_batch_dimensions(
    *,
    batches: list[dict],
    selected_indexes: list[int],
    packet_dimensions: list[str],
) -> list[str]:
    """Require assessments for selected exploded batches, including custom dimensions."""
    dimensions: list[str] = []
    declared = set(packet_dimensions)
    if not selected_indexes:
        raise PacketValidationError("Error: no selected batches.")
    for index in selected_indexes:
        if type(index) is not int or not 0 <= index < len(batches):
            raise PacketValidationError(
                "Error: selected batch index is outside the packet."
            )
        batch = batches[index]
        raw = batch.get("dimensions") if isinstance(batch, dict) else None
        if not isinstance(raw, list) or not raw or any(
            not isinstance(dim, str) or not dim.strip() or dim.strip() not in declared
            for dim in raw
        ):
            raise PacketValidationError(
                f"Error: batch {index + 1} has no valid declared dimension scope."
            )
        dimensions.extend(raw)
    return normalize_dimension_list(dimensions)


def scored_dimensions_for_lang(lang_name: str) -> list[str]:
    """Return the dimensions one language scores, in payload order.

    This is the batch layer's live source: ``orchestrator`` (the run-batches
    door and the run re-import) and ``execution_phases`` import this name from
    here, so the delegation to the canonical accessor in
    ``dimensions/data.py`` is what keeps their whitelist identical to the
    prepare/import doors'. One definition of the scored set, no drift.
    """
    return _canonical_scored_dimensions_for_lang(lang_name)

def ensure_packet_dimensions_scored(
    *,
    packet_dims: list[str],
    scored_dims: list[str],
    lang_name: str,
    source: str,
    allow_partial: bool,
) -> None:
    """Refuse selected packet dimensions the current language data does not score.

    Packet metadata outlives the language data that produced it: a
    ``languages/<lang>/review_data/dimensions.override.json`` removed or edited
    between prepare and run, or a packet written by an older build. Left
    unchecked, the coverage gate demands an assessment for a dimension the
    import validator refuses, so the run can only fail after the review work
    is done. Refusing here — before any batch launches or any replay merges —
    keeps the gate's promise satisfiable: every dimension it demands is one
    the current language data scores. Callers pass the scored set they already
    derived for the run, so the check honours the same language data the
    rest of the run sees. An explicit ``--allow-partial`` run keeps its
    override semantics: callers filter the selection with
    :func:`partition_stale_batches` *before* this gate, so a stale batch is
    skipped instead of executed and refused at import. The early return below
    remains as defence for callers that have not filtered.

    The failure class is :class:`PacketValidationError` (exit 2): a stale
    packet is an input problem — regenerate it (``--prepare``) or skip the
    stale batches (``--only-batches``) — the same class as the other packet
    shape checks in this module and in ``do_import_run``.
    """
    if allow_partial:
        return
    scored = {
        normalize_dimension_name(dim)
        for dim in normalize_dimension_list(scored_dims)
    }
    if not scored:
        return
    stale = [
        dim
        for dim in normalize_dimension_list(packet_dims)
        if normalize_dimension_name(dim) not in scored
    ]
    if not stale:
        return
    raise PacketValidationError(
        f"Error: {source} declare dimensions language '{lang_name}' does not "
        f"score: {format_name_list(stale)}. "
        f"Valid dimensions: {', '.join(sorted(scored))}. "
        "The language's review dimension data changed since this packet was "
        "prepared; restore the removed dimension override, re-run "
        "'amussis review --prepare', or select only the scoreable batches "
        "with --only-batches.",
    )


def partition_stale_batches(
    *,
    batches: list[dict],
    selected_indexes: list[int],
    scored_dims: list[str],
) -> tuple[list[int], list[str]]:
    """Split a selection into scoreable batch indexes and stale dimensions.

    Both callers explode the packet to single-dimension batches first, so a
    batch either targets one scored dimension or exactly one the current
    language data does not score. Under ``--allow-partial`` the stale batches
    are skipped instead of executed-and-refused: their assessments can never be
    imported (the import validator stores no score outside the scored set), so
    running them only burns the review work. Comparison is canonical; the
    stale names keep packet order and are deduplicated.
    """
    scored = {
        normalize_dimension_name(dim)
        for dim in normalize_dimension_list(scored_dims)
    }
    if not scored:
        return list(selected_indexes), []
    scoreable: list[int] = []
    stale: list[str] = []
    seen: set[str] = set()
    for index in selected_indexes:
        batch = batches[index] if 0 <= index < len(batches) else None
        raw = batch.get("dimensions") if isinstance(batch, dict) else None
        names = [
            dim.strip()
            for dim in (raw if isinstance(raw, list) else [])
            if isinstance(dim, str) and dim.strip()
        ]
        stale_names = [
            dim for dim in names if normalize_dimension_name(dim) not in scored
        ]
        if stale_names:
            for dim in stale_names:
                canonical = normalize_dimension_name(dim)
                if canonical not in seen:
                    seen.add(canonical)
                    stale.append(dim)
            continue
        scoreable.append(index)
    return scoreable, stale


def print_skipped_stale_batches_notice(
    *,
    stale_dims: list[str],
    skipped_count: int,
    colorize_fn,
) -> None:
    """Name the batches ``--allow-partial`` skips, and why they cannot import."""
    print(
        colorize_fn(
            f"  Warning: --allow-partial skipped {skipped_count} selected "
            "batch(es) for dimension(s) the current language data does not "
            f"score: {format_name_list(stale_dims)}. A score outside the scored set "
            "is never stored, so their assessments cannot be imported; run "
            "'amussis review --prepare' to score them, or drop "
            "--allow-partial to refuse the selection instead.",
            "yellow",
        )
    )


def missing_scored_dimensions(
    *,
    selected_dims: list[str],
    scored_dims: list[str],
) -> list[str]:
    """Scored dimensions the selection does not cover, compared canonically.

    The selection can hold a pre-rename spelling (a packet written by an older
    build), so both sides are normalised: a raw-vs-canonical compare would
    demand a dimension the run already covers.
    """
    selected = {normalize_dimension_name(dim) for dim in selected_dims}
    return [
        dim for dim in scored_dims if normalize_dimension_name(dim) not in selected
    ]


def missing_dimensions_command(*, missing_dims: list[str], scan_path: str) -> str:
    """Return rerun command for missing subjective dimensions.

    ``--prepare`` only writes the packet, so pairing it with
    ``--scan-after-import`` promised an import and a scan that mode never
    performs. ``--run-batches`` is the mode that actually runs the missing
    batches, imports their assessments, and honours the follow-up scan.
    """
    base = "amussis review --run-batches --scan-after-import"
    if scan_path and scan_path != ".":
        base += f" --path {shlex.quote(scan_path)}"
    if missing_dims:
        base += f" --dimensions {','.join(safe_display(dim) for dim in missing_dims)}"
    return base


def print_preflight_dimension_scope_notice(
    *,
    selected_dims: list[str],
    scored_dims: list[str],
    explicit_selection: bool,
    scan_path: str,
    colorize_fn,
) -> None:
    """Print trigger-time notice when run scope is a scored-dimension subset."""
    if not scored_dims:
        return
    missing_dims = missing_scored_dimensions(
        selected_dims=selected_dims,
        scored_dims=scored_dims,
    )
    if not missing_dims:
        return

    scored_canonical = {normalize_dimension_name(dim) for dim in scored_dims}
    covered_count = len(
        {
            normalize_dimension_name(dim)
            for dim in selected_dims
            if normalize_dimension_name(dim) in scored_canonical
        }
    )
    scope_reason = (
        "explicit dimension or batch selection"
        if explicit_selection
        else "language default review dimension set"
    )
    tone = "yellow" if explicit_selection else "red"
    print(
        colorize_fn(
            "  WARNING: this run targets "
            f"{covered_count}/{len(scored_dims)} scored subjective dimensions "
            f"({scope_reason}).",
            tone,
        )
    )
    preview = ", ".join(safe_display(dim) for dim in missing_dims[:5])
    if len(missing_dims) > 5:
        preview = f"{preview}, +{len(missing_dims) - 5} more"
    print(colorize_fn(f"  Missing from this run: {preview}", "yellow"))
    print(
        colorize_fn(
            "  Rerun missing dimensions: "
            f"`{missing_dimensions_command(missing_dims=missing_dims, scan_path=scan_path)}`",
            "dim",
        )
    )


def print_import_dimension_coverage_notice(
    *,
    assessed_dims: list[str],
    scored_dims: list[str],
    scan_path: str,
    colorize_fn,
) -> list[str]:
    """Print result-time notice when merged import covers only a subset."""
    if not scored_dims:
        return []
    missing_dims = missing_scored_dimensions(
        selected_dims=assessed_dims,
        scored_dims=scored_dims,
    )
    if not missing_dims:
        return []

    covered_count = len([dim for dim in assessed_dims if dim in set(scored_dims)])
    print(
        colorize_fn(
            "  Coverage gap: imported assessments for "
            f"{covered_count}/{len(scored_dims)} scored subjective dimensions.",
            "yellow",
        )
    )
    preview = ", ".join(safe_display(dim) for dim in missing_dims[:5])
    if len(missing_dims) > 5:
        preview = f"{preview}, +{len(missing_dims) - 5} more"
    print(colorize_fn(f"  Still missing: {preview}", "yellow"))
    print(
        colorize_fn(
            "  Run to cover missing dimensions: "
            f"`{missing_dimensions_command(missing_dims=missing_dims, scan_path=scan_path)}`",
            "dim",
        )
    )
    return missing_dims


def enforce_trusted_import_coverage_gate(
    *,
    missing_dims: list[str],
    selected_dims: list[str],
    allow_partial: bool,
    scan_path: str,
    colorize_fn,
) -> None:
    """Block trusted assessment import when selected assessment dimensions are missing.

    ``missing_dims`` and ``selected_dims`` can hold different spellings of one
    dimension (a packet written by an older build), so the intersection is
    canonical; the printed entries stay the selection's own spellings.
    """
    missing_canonical = {normalize_dimension_name(dim) for dim in missing_dims}
    missing_selected_dims = [
        dim for dim in selected_dims if normalize_dimension_name(dim) in missing_canonical
    ]
    if not missing_selected_dims:
        return
    if allow_partial:
        print(
            colorize_fn(
                "  Coverage override: importing with missing selected dimensions "
                f"because {TRUSTED_IMPORT_COVERAGE_OVERRIDE_FLAG} is enabled.",
                "yellow",
            )
        )
        return

    preview = ", ".join(safe_display(dim) for dim in missing_selected_dims[:5])
    if len(missing_selected_dims) > 5:
        preview = f"{preview}, +{len(missing_selected_dims) - 5} more"
    print(colorize_fn(f"  Missing dimensions: {preview}", "yellow"), file=sys.stderr)
    print(
        colorize_fn(
            "  Retry with full coverage or explicitly bypass with "
            f"{TRUSTED_IMPORT_COVERAGE_OVERRIDE_FLAG}.",
            "yellow",
        ),
        file=sys.stderr,
    )
    print(
        colorize_fn(
            "  Suggested rerun: "
            f"`{missing_dimensions_command(missing_dims=missing_selected_dims, scan_path=scan_path)}`",
            "dim",
        ),
        file=sys.stderr,
    )
    raise UsageError(
        "Error: trusted assessment import blocked due to incomplete selected-dimension coverage."
    )


__all__ = [
    "collect_reviewed_files_from_batches",
    "enforce_trusted_import_coverage_gate",
    "ensure_packet_dimensions_scored",
    "missing_dimensions_command",
    "missing_scored_dimensions",
    "normalize_dimension_list",
    "partition_stale_batches",
    "print_import_dimension_coverage_notice",
    "print_preflight_dimension_scope_notice",
    "print_review_quality",
    "print_skipped_stale_batches_notice",
    "require_batches",
    "scored_dimensions_for_lang",
    "selected_batch_dimensions",
    "validate_runner",
]
