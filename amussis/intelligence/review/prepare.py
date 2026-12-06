"""Review preparation: prepare_holistic_review, batches."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from amussis.base.discovery.source import (
    disable_file_cache,
    enable_file_cache,
    is_file_cache_enabled,
)
from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.intelligence.review._prepare.helpers import append_full_sweep_batch
from amussis.intelligence.review.context import (
    build_review_context,
    serialize_context,
)
from amussis.intelligence.review.context_holistic.orchestrator import (
    build_holistic_context,
)
from amussis.intelligence.review.dimensions.data import load_dimensions_for_lang
from amussis.intelligence.review.dimensions.lang import get_lang_guidance
from amussis.intelligence.review.dimensions.selection import resolve_dimensions
from amussis.intelligence.review.prepare_batches_builders import (
    batch_concerns as _batch_concerns,
)
from amussis.intelligence.review.prepare_batches_builders import (
    build_investigation_batches as _build_investigation_batches,
)
from amussis.intelligence.review.prepare_batches_builders import (
    filter_batches_to_dimensions as _filter_batches_to_dimensions,
)
from amussis.intelligence.review.prepare_holistic_batches import (
    HolisticBatchAssemblyDependencies,
    assemble_holistic_batches,
)
from amussis.intelligence.review.prepare_holistic_orchestration import (
    HolisticPrepareDependencies,
    prepare_holistic_review_payload,
)

if TYPE_CHECKING:
    from amussis.languages._framework.base.types import LangRuntimeContract
    from amussis.state_io import StateModel

logger = logging.getLogger(__name__)

@dataclass
class HolisticReviewPrepareOptions:
    """Configuration bundle for holistic review preparation."""

    dimensions: list[str] | None = None
    files: list[str] | None = None
    include_full_sweep: bool = False
    max_files_per_batch: int | None = None
    include_issue_history: bool = False
    issue_history_max_issues: int = 30
    issue_history_max_batch_items: int = 20

def prepare_holistic_review(
    path: Path,
    lang: LangRuntimeContract,
    state: StateModel,
    options: HolisticReviewPrepareOptions | None = None,
) -> dict[str, object]:
    """Prepare holistic review data for agent consumption. Returns structured dict."""
    resolved_options = options or HolisticReviewPrepareOptions()
    deps = HolisticPrepareDependencies(
        is_file_cache_enabled_fn=is_file_cache_enabled,
        enable_file_cache_fn=enable_file_cache,
        disable_file_cache_fn=disable_file_cache,
        build_holistic_context_fn=build_holistic_context,
        build_review_context_fn=build_review_context,
        load_dimensions_for_lang_fn=load_dimensions_for_lang,
        resolve_dimensions_fn=resolve_dimensions,
        get_lang_guidance_fn=get_lang_guidance,
        assemble_holistic_batches_fn=assemble_holistic_batches,
        holistic_batch_deps=HolisticBatchAssemblyDependencies(
            build_investigation_batches_fn=_build_investigation_batches,
            batch_concerns_fn=_batch_concerns,
            filter_batches_to_dimensions_fn=_filter_batches_to_dimensions,
            append_full_sweep_batch_fn=append_full_sweep_batch,
            log_best_effort_failure_fn=log_best_effort_failure,
            logger=logger,
        ),
        serialize_context_fn=serialize_context,
    )
    return prepare_holistic_review_payload(
        path,
        lang,
        state,
        resolved_options,
        deps=deps,
    )
