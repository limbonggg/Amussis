"""Orchestration helpers for holistic review payload preparation."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from amussis.base.runtime_state import RuntimeContext
from amussis.intelligence.review._context.models import HolisticContext, ReviewContext
from amussis.intelligence.review._prepare.helpers import HOLISTIC_WORKFLOW

if TYPE_CHECKING:
    from amussis.intelligence.review.prepare import HolisticReviewPrepareOptions
    from amussis.languages.framework import LangRuntimeContract
    from amussis.state_io import StateModel

from .prepare_holistic_batches import HolisticBatchAssemblyDependencies
from .prepare_holistic_payload_parts import (
    _attach_issue_history_context,
    _build_selected_prompts,
)
from .prepare_holistic_scope import (
    canonical_project_path,
    collect_allowed_review_files,
    test_zone_paths,
)
from amussis.base.coercions import coerce_mapping


def _resolve_review_files(
    path: Path,
    lang: LangRuntimeContract,
    options: HolisticReviewPrepareOptions,
) -> tuple[list[str], set[str]]:
    """Resolve scoped review files and the allowed-review-file set."""
    discovered_files = (
        options.files
        if options.files is not None
        else (lang.file_finder(path) if lang.file_finder else [])
    )
    allowed = collect_allowed_review_files(discovered_files, lang, base_path=path)
    scoped_files: list[str] = []
    seen: set[str] = set()
    for filepath in discovered_files:
        canonical = canonical_project_path(filepath)
        if canonical is None or canonical not in allowed or canonical in seen:
            continue
        seen.add(canonical)
        scoped_files.append(canonical)
    return scoped_files, allowed


def _build_review_contexts(
    path: Path,
    lang: LangRuntimeContract,
    state: StateModel,
    review_files: list[str],
    *,
    is_file_cache_enabled_fn,
    enable_file_cache_fn,
    disable_file_cache_fn,
    build_holistic_context_fn,
    build_review_context_fn,
) -> tuple[HolisticContext, ReviewContext]:
    """Build holistic and review contexts, managing the file cache lifecycle."""
    already_cached = is_file_cache_enabled_fn()
    if not already_cached:
        enable_file_cache_fn()
    try:
        context = HolisticContext.from_raw(
            build_holistic_context_fn(path, lang, state, files=review_files)
        )
        review_ctx = build_review_context_fn(path, lang, state, files=review_files)
    finally:
        if not already_cached:
            disable_file_cache_fn()
    return context, review_ctx


@dataclass
class _DimensionContext:
    """Resolved dimension configuration for holistic review."""

    dims: list[str]
    holistic_prompts: dict[str, Any]
    per_file_prompts: dict[str, Any]
    system_prompt: str
    lang_guide: dict[str, object]
    invalid_requested: list[str]
    invalid_default: list[str]


class IsFileCacheEnabledFn(Protocol):
    """Contract for querying the scan-scoped file cache flag."""

    def __call__(self, *, runtime: RuntimeContext | None = None) -> bool: ...


class EnableFileCacheFn(Protocol):
    """Contract for starting a scan-scoped cache pass."""

    def __call__(self, *, runtime: RuntimeContext | None = None) -> None: ...


class DisableFileCacheFn(Protocol):
    """Contract for ending a scan-scoped cache pass."""

    def __call__(self, *, runtime: RuntimeContext | None = None) -> None: ...


class BuildHolisticContextFn(Protocol):
    """Contract for gathering codebase-wide holistic review data."""

    def __call__(
        self,
        path: Path,
        lang: LangRuntimeContract,
        state: StateModel,
        files: list[str] | None = None,
    ) -> dict[str, object]: ...


class BuildReviewContextFn(Protocol):
    """Contract for gathering codebase conventions for contextual evaluation."""

    def __call__(
        self,
        path: Path,
        lang: LangRuntimeContract,
        state: StateModel,
        files: list[str] | None = None,
    ) -> ReviewContext: ...


class ResolveDimensionsFn(Protocol):
    """Contract for resolving review dimensions by precedence policy."""

    def __call__(
        self,
        *,
        cli_dimensions: list[str] | None,
        lang_name: str | None = None,
        default_dimensions: list[str] | None = None,
    ) -> list[str]: ...


LoadDimensionsForLangFn = Callable[
    [str], tuple[list[str], dict[str, dict[str, object]], str]
]
GetLangGuidanceFn = Callable[[str], dict[str, object]]
SerializeContextFn = Callable[[ReviewContext], dict[str, Any]]


class AssembleHolisticBatchesFn(Protocol):
    """Contract for assembling scoped holistic investigation batches."""

    def __call__(
        self,
        holistic_ctx: HolisticContext,
        *,
        lang: LangRuntimeContract,
        repo_root: Path,
        state: StateModel,
        dims: list[str],
        allowed_review_files: set[str],
        scoped_file_count: int,
        include_full_sweep: bool,
        max_files_per_batch: int | None,
        deps: HolisticBatchAssemblyDependencies,
    ) -> list[dict[str, Any]]: ...


@dataclass(frozen=True)
class HolisticPrepareDependencies:
    """Injected collaborators used by holistic payload orchestration."""

    is_file_cache_enabled_fn: IsFileCacheEnabledFn
    enable_file_cache_fn: EnableFileCacheFn
    disable_file_cache_fn: DisableFileCacheFn
    build_holistic_context_fn: BuildHolisticContextFn
    build_review_context_fn: BuildReviewContextFn
    load_dimensions_for_lang_fn: LoadDimensionsForLangFn
    resolve_dimensions_fn: ResolveDimensionsFn
    get_lang_guidance_fn: GetLangGuidanceFn
    assemble_holistic_batches_fn: AssembleHolisticBatchesFn
    holistic_batch_deps: HolisticBatchAssemblyDependencies
    serialize_context_fn: SerializeContextFn


def _resolve_dimension_context(
    lang_name: str,
    options: HolisticReviewPrepareOptions,
    *,
    load_dimensions_for_lang_fn: LoadDimensionsForLangFn,
    resolve_dimensions_fn: ResolveDimensionsFn,
    get_lang_guidance_fn: GetLangGuidanceFn,
) -> _DimensionContext:
    """Load, resolve, and validate dimensions for the review."""
    default_dims, holistic_prompts, system_prompt = load_dimensions_for_lang_fn(lang_name)
    _, per_file_prompts, _ = load_dimensions_for_lang_fn(lang_name)
    dims = resolve_dimensions_fn(
        cli_dimensions=options.dimensions,
        default_dimensions=default_dims,
    )
    lang_guide = get_lang_guidance_fn(lang_name)
    valid_dims = set(holistic_prompts) | set(per_file_prompts)
    invalid_requested = [
        dim for dim in (options.dimensions or []) if dim not in valid_dims
    ]
    invalid_default = [dim for dim in default_dims if dim not in valid_dims]
    return _DimensionContext(
        dims=dims,
        holistic_prompts=holistic_prompts,
        per_file_prompts=per_file_prompts,
        system_prompt=system_prompt,
        lang_guide=lang_guide,
        invalid_requested=invalid_requested,
        invalid_default=invalid_default,
    )


def _base_holistic_payload(
    lang: LangRuntimeContract,
    dim_ctx: _DimensionContext,
    selected_prompts: dict[str, dict[str, object]],
    context: HolisticContext,
    review_ctx: ReviewContext,
    deps: HolisticPrepareDependencies,
) -> dict[str, Any]:
    return {
        "command": "review",
        "mode": "holistic",
        "language": lang.name,
        "dimensions": dim_ctx.dims,
        "dimension_prompts": selected_prompts,
        "lang_guidance": dim_ctx.lang_guide,
        "holistic_context": context.to_dict(),
        "review_context": deps.serialize_context_fn(review_ctx),
        "system_prompt": dim_ctx.system_prompt,
        "total_files": context.codebase_stats.get("total_files", 0),
        "workflow": HOLISTIC_WORKFLOW,
        "invalid_dimensions": {
            "requested": dim_ctx.invalid_requested,
            "default": dim_ctx.invalid_default,
        },
    }


def prepare_holistic_review_payload(
    path: Path,
    lang: LangRuntimeContract,
    state: StateModel,
    options: HolisticReviewPrepareOptions,
    *,
    deps: HolisticPrepareDependencies,
) -> dict[str, object]:
    """Prepare holistic review payload with injected dependencies for patchability."""
    scoped_files, allowed_review_files = _resolve_review_files(path, lang, options)

    context, review_ctx = _build_review_contexts(
        path,
        lang,
        state,
        scoped_files,
        is_file_cache_enabled_fn=deps.is_file_cache_enabled_fn,
        enable_file_cache_fn=deps.enable_file_cache_fn,
        disable_file_cache_fn=deps.disable_file_cache_fn,
        build_holistic_context_fn=deps.build_holistic_context_fn,
        build_review_context_fn=deps.build_review_context_fn,
    )

    dim_ctx = _resolve_dimension_context(
        lang.name,
        options,
        load_dimensions_for_lang_fn=deps.load_dimensions_for_lang_fn,
        resolve_dimensions_fn=deps.resolve_dimensions_fn,
        get_lang_guidance_fn=deps.get_lang_guidance_fn,
    )

    include_full_sweep = bool(options.include_full_sweep)
    if options.dimensions:
        include_full_sweep = False
    batches = deps.assemble_holistic_batches_fn(
        context,
        lang=lang,
        repo_root=path,
        state=state,
        dims=dim_ctx.dims,
        allowed_review_files=allowed_review_files,
        scoped_file_count=len(scoped_files),
        include_full_sweep=include_full_sweep,
        max_files_per_batch=options.max_files_per_batch,
        deps=deps.holistic_batch_deps,
    )

    selected_prompts = _build_selected_prompts(
        dim_ctx.dims,
        dim_ctx.holistic_prompts,
        dim_ctx.per_file_prompts,
    )

    payload = _base_holistic_payload(
        lang, dim_ctx, selected_prompts, context, review_ctx, deps
    )

    batches = _attach_issue_history_context(
        payload,
        batches,
        state,
        options,
        allowed_review_files,
        test_zone_files=test_zone_paths(lang),
    )

    _attach_dimension_contexts(payload, batches, state)
    payload["investigation_batches"] = batches
    return payload


MAX_DIMENSION_INSIGHTS = 12


def _cap_insights(insights: list[Any]) -> tuple[list[Any], int]:
    """Return ``(kept, omitted)`` for one insight list, newest last."""
    if len(insights) <= MAX_DIMENSION_INSIGHTS:
        return insights, 0
    omitted = len(insights) - MAX_DIMENSION_INSIGHTS
    return insights[-MAX_DIMENSION_INSIGHTS:], omitted


def _cap_packet_dimension_contexts(
    contexts: dict[str, Any],
) -> dict[str, Any]:
    """Copy *contexts* with each dimension's insights capped.

    The input is the live ``state["dimension_contexts"]`` mapping; it is never
    mutated, so import and strength backfill still see every stored insight.
    A capped dimension discloses the omission via ``insights_omitted`` and
    ``insight_count`` (the pre-cap total) alongside the kept ``insights``.
    """
    capped: dict[str, Any] = {}
    for dimension, raw_context in contexts.items():
        if not isinstance(raw_context, dict):
            continue
        raw_insights = raw_context.get("insights")
        if not isinstance(raw_insights, list):
            continue
        kept, omitted = _cap_insights(raw_insights)
        context = dict(raw_context)
        context["insights"] = kept
        if omitted:
            context["insights_omitted"] = omitted
            context["insight_count"] = len(raw_insights)
        capped[dimension] = context
    return capped


def _attach_dimension_contexts(
    payload: dict[str, Any], batches: list[dict], state: StateModel
) -> None:
    dim_contexts = coerce_mapping(state.get("dimension_contexts"))
    if not isinstance(dim_contexts, dict) or not dim_contexts:
        return
    payload["dimension_contexts"] = _cap_packet_dimension_contexts(dim_contexts)
    for batch_item in batches:
        _attach_batch_dimension_contexts(batch_item, dim_contexts)


def _attach_batch_dimension_contexts(
    batch_item: dict, all_contexts: dict[str, Any]
) -> None:
    batch_dims = batch_item.get("dimensions", [])
    if not isinstance(batch_dims, list):
        return
    compact_contexts = _compact_batch_dimension_contexts(
        dimensions=batch_dims,
        all_contexts=all_contexts,
    )
    if compact_contexts:
        batch_item["dimension_contexts"] = compact_contexts


def _compact_insight(item: dict) -> dict[str, object]:
    insight: dict[str, object] = {"header": str(item.get("header", "")).strip()}
    if bool(item.get("settled", False)):
        insight["settled"] = True
    if bool(item.get("positive", False)):
        insight["positive"] = True
    return insight


def _compact_insights(
    raw_insights: list[Any],
) -> tuple[list[dict[str, object]], int, int]:
    headerful = [
        item
        for item in raw_insights
        if isinstance(item, dict) and str(item.get("header", "")).strip()
    ]
    kept, omitted = _cap_insights(headerful)
    return [_compact_insight(item) for item in kept], omitted, len(headerful)


def _compact_context(
    insights: list[dict[str, object]], *, omitted: int, header_count: int
) -> dict[str, Any]:
    context: dict[str, Any] = {"insights": insights}
    if omitted:
        context["insights_omitted"] = omitted
        context["insight_count"] = header_count
    return context


def _compact_batch_dimension_contexts(
    *,
    dimensions: list[str],
    all_contexts: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    """Attach a prompt-facing slice of dimension contexts for each batch.

    Batch prompts only need insight headers and settled/positive flags. Keeping
    this payload compact avoids duplicating full insight descriptions across all
    batches while preserving packet-level full context in payload["dimension_contexts"].
    The same per-dimension cap is applied here, with the omitted count carried on
    the compact context so a truncated prompt is observable, not silent.
    """
    compact: dict[str, dict[str, Any]] = {}
    for dimension in dimensions:
        raw_context = all_contexts.get(dimension)
        if not isinstance(raw_context, dict):
            continue
        raw_insights = raw_context.get("insights")
        if not isinstance(raw_insights, list):
            continue
        insights, omitted, header_count = _compact_insights(raw_insights)
        if not insights:
            continue
        compact[dimension] = _compact_context(
            insights, omitted=omitted, header_count=header_count
        )
    return compact


__all__ = [
    "HolisticPrepareDependencies",
    "MAX_DIMENSION_INSIGHTS",
    "prepare_holistic_review_payload",
]
