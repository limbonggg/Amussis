"""Internal batch assembly boundary for holistic review preparation."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from .prepare_batches_builders import (
    attach_evidence_manifest,
    protected_files_by_dimension,
)
from .prepare_holistic_scope import (
    file_in_allowed_scope,
    filter_batches_to_file_scope,
    test_zone_paths,
)

if TYPE_CHECKING:
    from amussis.state_io import StateModel

_CONCERN_BATCH_DIMENSION = "design_coherence"


class BuildInvestigationBatchesFn(Protocol):
    """Contract for the per-dimension investigation batch builder."""

    def __call__(
        self,
        holistic_ctx,
        lang: object,
        *,
        repo_root: Path | None = None,
        max_files_per_batch: int | None = None,
        state: StateModel | None = None,
    ) -> list[dict[str, Any]]: ...


class BatchConcernsFn(Protocol):
    """Contract for building an investigation batch from concern signals."""

    def __call__(
        self,
        concerns: list,
        *,
        max_files: int | None = None,
        active_dimensions: list[str] | None = None,
    ) -> dict | None: ...


class FilterBatchesToDimensionsFn(Protocol):
    """Contract for filtering batches down to the active dimension set."""

    def __call__(
        self,
        batches: list[dict],
        dimensions: list[str],
        *,
        fallback_max_files: int | None = 80,
    ) -> list[dict]: ...


class AppendFullSweepBatchFn(Protocol):
    """Contract for appending the cross-cutting full-codebase batch."""

    def __call__(
        self,
        *,
        batches: list[dict[str, Any]],
        dims: list[str],
        scoped_file_count: int | None = None,
    ) -> None: ...


class LogBestEffortFailureFn(Protocol):
    """Contract for recording non-fatal fallback failures."""

    def __call__(self, logger: logging.Logger, action: str, exc: Exception) -> None: ...


@dataclass(frozen=True)
class HolisticBatchAssemblyDependencies:
    """Injected collaborators for holistic batch assembly."""

    build_investigation_batches_fn: BuildInvestigationBatchesFn
    batch_concerns_fn: BatchConcernsFn
    filter_batches_to_dimensions_fn: FilterBatchesToDimensionsFn
    append_full_sweep_batch_fn: AppendFullSweepBatchFn
    log_best_effort_failure_fn: LogBestEffortFailureFn
    logger: logging.Logger


def _merge_batch_payload(
    batches: list[dict[str, Any]],
    incoming_batch: dict[str, Any],
) -> None:
    """Merge concern payload into an existing dimension batch when available."""
    incoming_dimensions = incoming_batch.get("dimensions")
    for existing in batches:
        if existing.get("dimensions") != incoming_dimensions:
            continue
        existing["concern_signals"] = incoming_batch.get("concern_signals", [])
        existing["concern_signal_count"] = incoming_batch.get("concern_signal_count", 0)
        if "concern_signals_dropped" in incoming_batch:
            existing["concern_signals_dropped"] = incoming_batch["concern_signals_dropped"]
        judgment_counts = incoming_batch.get("judgment_finding_counts")
        if judgment_counts:
            existing["judgment_finding_counts"] = judgment_counts
        return
    batches.append(incoming_batch)


def _append_concerns_batch(
    batches: list[dict[str, Any]],
    state: StateModel,
    dims: list[str],
    allowed_review_files: set[str],
    max_files_per_batch: int | None,
    *,
    batch_concerns_fn: BatchConcernsFn,
    log_best_effort_failure_fn: LogBestEffortFailureFn,
    log: logging.Logger,
) -> None:
    """Append concern-signal evidence when the active dimensions can consume it."""
    if _CONCERN_BATCH_DIMENSION not in dims:
        return
    try:
        from amussis.engine.concerns import generate_concerns

        concerns = generate_concerns(state)
        concerns = [
            concern
            for concern in concerns
            if file_in_allowed_scope(getattr(concern, "file", ""), allowed_review_files)
        ]
        concerns_batch = batch_concerns_fn(
            concerns,
            max_files=max_files_per_batch,
            active_dimensions=dims,
        )
        if concerns_batch:
            _merge_batch_payload(batches, concerns_batch)
    except (ImportError, AttributeError, TypeError, ValueError) as exc:
        log_best_effort_failure_fn(log, "generate review concern batch", exc)


def assemble_holistic_batches(
    holistic_ctx,
    *,
    lang: object,
    repo_root: Path,
    state: StateModel,
    dims: list[str],
    allowed_review_files: set[str],
    scoped_file_count: int,
    include_full_sweep: bool,
    max_files_per_batch: int | None,
    deps: HolisticBatchAssemblyDependencies,
) -> list[dict[str, Any]]:
    """Build, enrich, and scope holistic investigation batches in one place.

    ``scoped_file_count`` is the review's discovery census (``len(scoped_files)``).
    ``allowed_review_files`` holds exactly one canonical project-relative
    spelling per accepted file; files that resolve outside the project or the
    declared scan root are absent from it.
    """
    batches = deps.build_investigation_batches_fn(
        holistic_ctx,
        lang,
        repo_root=repo_root,
        max_files_per_batch=max_files_per_batch,
        state=state,
    )

    _append_concerns_batch(
        batches,
        state,
        dims,
        allowed_review_files,
        max_files_per_batch,
        batch_concerns_fn=deps.batch_concerns_fn,
        log_best_effort_failure_fn=deps.log_best_effort_failure_fn,
        log=deps.logger,
    )

    batches = deps.filter_batches_to_dimensions_fn(
        batches,
        dims,
        fallback_max_files=max_files_per_batch,
    )
    attach_evidence_manifest(
        batches,
        holistic_ctx,
        protected_by_dimension=protected_files_by_dimension(state),
    )
    if include_full_sweep:
        deps.append_full_sweep_batch_fn(
            batches=batches,
            dims=dims,
            scoped_file_count=scoped_file_count,
        )
    return filter_batches_to_file_scope(
        batches,
        allowed_files=allowed_review_files,
        test_zone_files=test_zone_paths(lang),
    )


__all__ = [
    "HolisticBatchAssemblyDependencies",
    "assemble_holistic_batches",
]
