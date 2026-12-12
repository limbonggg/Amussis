"""Subjective code review: context building, file selection, and issue import.

Amussis prepares structured review data (context + file batches + prompts)
for an AI agent to evaluate. The agent returns structured issues that are
imported back into state like any other detector.

This package is the sanctioned import surface for the review-policy
slice: ``app.commands.review`` keeps command orchestration, CLI policy,
and terminal rendering as thin shells around the policy cores here, and
callers reach those cores through this package — either by importing a
submodule by path (``intelligence.review.importing.policy``,
``intelligence.review.packet.build``, ``intelligence.review.dimensions.parse``,
and the rest of the policy modules) or through the lazy facade below,
which re-exports the shared review types and builders (dimensions,
personas, packet preparation, selection hashing, and the sibling
``intelligence.integrity`` subjective-review helpers). The facade
performs no orchestration and no command policy; it only names the
public surface.

No LLM calls happen here — this package is pure Python domain logic.

Re-exports are resolved lazily (PEP 562 ``__getattr__``): importing a
submodule like ``intelligence.review.importing.policy`` must not drag the
whole review stack in — shared review types import it from ``app`` on the
cold path, and an eager ``__init__`` cost ~259 ms there.
"""

from __future__ import annotations

from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any

from amussis.engine.contracts.issues import utc_now
from amussis.engine.contracts.state_types import StateModel
from amussis.intelligence.review.importing.contracts_types import ReviewImportPayload

if TYPE_CHECKING:
    from amussis.state_io import ScanDiff
    from amussis.intelligence.integrity import (
        is_holistic_subjective_issue,
        is_subjective_review_open,
        subjective_review_open_breakdown,
        unassessed_subjective_dimensions,
    )
    from amussis.intelligence.review.context import ReviewContext, build_review_context
    from amussis.intelligence.review.context_holistic.orchestrator import (
        build_holistic_context,
    )
    from amussis.intelligence.review.dimensions.data import load_dimensions_for_lang
    from amussis.intelligence.review.dimensions.holistic import (
        DIMENSION_PROMPTS,
        DIMENSIONS,
        REVIEW_SYSTEM_PROMPT,
    )
    from amussis.intelligence.review.dimensions.lang import (
        HOLISTIC_DIMENSIONS_BY_LANG,
        LANG_GUIDANCE,
        get_lang_guidance,
    )
    from amussis.intelligence.review.dimensions.selection import resolve_dimensions
    from amussis.intelligence.review.personas import PERSONAS, Persona, assign_personas
    from amussis.intelligence.review.prepare import (
        HolisticReviewPrepareOptions,
        prepare_holistic_review,
    )
    from amussis.intelligence.review.prepare_batches_builders import (
        build_investigation_batches,
    )
    from amussis.intelligence.review.selection import hash_file


_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "DIMENSIONS": ("amussis.intelligence.review.dimensions.holistic", "DIMENSIONS"),
    "DIMENSION_PROMPTS": ("amussis.intelligence.review.dimensions.holistic", "DIMENSION_PROMPTS"),
    "REVIEW_SYSTEM_PROMPT": ("amussis.intelligence.review.dimensions.holistic", "REVIEW_SYSTEM_PROMPT"),
    "HOLISTIC_DIMENSIONS_BY_LANG": ("amussis.intelligence.review.dimensions.lang", "HOLISTIC_DIMENSIONS_BY_LANG"),
    "LANG_GUIDANCE": ("amussis.intelligence.review.dimensions.lang", "LANG_GUIDANCE"),
    "get_lang_guidance": ("amussis.intelligence.review.dimensions.lang", "get_lang_guidance"),
    "load_dimensions_for_lang": ("amussis.intelligence.review.dimensions.data", "load_dimensions_for_lang"),
    "resolve_dimensions": ("amussis.intelligence.review.dimensions.selection", "resolve_dimensions"),
    "ReviewContext": ("amussis.intelligence.review.context", "ReviewContext"),
    "build_review_context": ("amussis.intelligence.review.context", "build_review_context"),
    "build_holistic_context": ("amussis.intelligence.review.context_holistic.orchestrator", "build_holistic_context"),
    "hash_file": ("amussis.intelligence.review.selection", "hash_file"),
    "HolisticReviewPrepareOptions": ("amussis.intelligence.review.prepare", "HolisticReviewPrepareOptions"),
    "prepare_holistic_review": ("amussis.intelligence.review.prepare", "prepare_holistic_review"),
    "build_investigation_batches": ("amussis.intelligence.review.prepare_batches_builders", "build_investigation_batches"),
    "PERSONAS": ("amussis.intelligence.review.personas", "PERSONAS"),
    "Persona": ("amussis.intelligence.review.personas", "Persona"),
    "assign_personas": ("amussis.intelligence.review.personas", "assign_personas"),
    "is_subjective_review_open": ("amussis.intelligence.integrity", "is_subjective_review_open"),
    "is_holistic_subjective_issue": ("amussis.intelligence.integrity", "is_holistic_subjective_issue"),
    "subjective_review_open_breakdown": ("amussis.intelligence.integrity", "subjective_review_open_breakdown"),
    "unassessed_subjective_dimensions": ("amussis.intelligence.integrity", "unassessed_subjective_dimensions"),
}


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is not None:
        module_name, attr = target
        value = getattr(import_module(module_name), attr)
        globals()[name] = value
        return value
    try:
        return import_module(f"{__name__}.{name}")
    except ModuleNotFoundError as exc:
        if exc.name != f"{__name__}.{name}":
            raise
        raise AttributeError(
            f"module {__name__!r} has no attribute {name!r}"
        ) from None


def __dir__() -> list[str]:
    return sorted({*globals(), *_LAZY_EXPORTS})


def import_review_issues(
    issues_data: ReviewImportPayload,
    state: StateModel,
    lang_name: str,
    *,
    project_root: Path | str | None = None,
    ignore: list[str] | None = None,
    ignore_metadata: dict[str, Any] | None = None,
    utc_now_fn=utc_now,
) -> ScanDiff:
    """Lazy wrapper to avoid import cycles during package initialization."""
    from amussis.intelligence.review.importing.per_file import (
        import_review_issues as _import_review_issues,
    )

    return _import_review_issues(
        issues_data,
        state,
        lang_name,
        project_root=project_root,
        ignore=ignore,
        ignore_metadata=ignore_metadata,
        utc_now_fn=utc_now_fn,
    )


def import_holistic_issues(
    issues_data: ReviewImportPayload,
    state: StateModel,
    lang_name: str,
    *,
    project_root: Path | str | None = None,
    preserve_open_issue_ids: set[str] | None = None,
    ignore: list[str] | None = None,
    ignore_metadata: dict[str, Any] | None = None,
    utc_now_fn=utc_now,
) -> ScanDiff:
    """Lazy wrapper to avoid import cycles during package initialization."""
    from amussis.intelligence.review.importing.holistic import (
        import_holistic_issues as _import_holistic_issues,
    )

    return _import_holistic_issues(
        issues_data,
        state,
        lang_name,
        project_root=project_root,
        preserve_open_issue_ids=preserve_open_issue_ids,
        ignore=ignore,
        ignore_metadata=ignore_metadata,
        utc_now_fn=utc_now_fn,
    )


__all__ = [
    "DIMENSIONS",
    "DIMENSION_PROMPTS",
    "REVIEW_SYSTEM_PROMPT",
    "HOLISTIC_DIMENSIONS_BY_LANG",
    "LANG_GUIDANCE",
    "get_lang_guidance",
    "load_dimensions_for_lang",
    "resolve_dimensions",
    "ReviewContext",
    "build_review_context",
    "build_holistic_context",
    "hash_file",
    "HolisticReviewPrepareOptions",
    "prepare_holistic_review",
    "build_investigation_batches",
    "PERSONAS",
    "Persona",
    "assign_personas",
    "import_review_issues",
    "import_holistic_issues",
    "is_subjective_review_open",
    "is_holistic_subjective_issue",
    "subjective_review_open_breakdown",
    "unassessed_subjective_dimensions",
]
