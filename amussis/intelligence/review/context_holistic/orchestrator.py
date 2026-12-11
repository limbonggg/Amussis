"""Holistic codebase-wide context gathering for cross-cutting review."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, cast

from amussis.base.discovery.file_paths import rel_to_project

from amussis.base.discovery.source import (

    disable_file_cache,

    enable_file_cache,

    is_file_cache_enabled,

)
from amussis.intelligence.review._context.models import HolisticContext
from amussis.intelligence.review.prepare_holistic_scope import canonical_project_path
from amussis.intelligence.review._context.structure import (
    compute_structure_context,
)
from amussis.intelligence.review.context_signals.ai import gather_ai_debt_signals
from amussis.intelligence.review.context_signals.auth import gather_auth_context
from amussis.intelligence.review.context_signals.migration import (
    MigrationLangConfig,
    gather_migration_signals,
)

if TYPE_CHECKING:
    from amussis.languages._framework.base.types import LangRuntimeContract
    from amussis.state_io import StateModel

from .budget import _abstractions_context, _codebase_stats
from .mechanical import gather_mechanical_evidence
from .readers import _read_file_contents
from .selection import (
    _api_surface_context,
    _architecture_context,
    _coupling_context,
    _dependencies_context,
    _error_strategy_context,
    _naming_conventions_context,
    _sibling_behavior_context,
    _testing_context,
    select_holistic_files,
)


def build_holistic_context(
    path: Path,
    lang: LangRuntimeContract,
    state: StateModel,
    files: list[str] | None = None,
) -> dict[str, object]:
    """Gather codebase-wide data for holistic review."""
    return build_holistic_context_model(path, lang, state, files=files).to_dict()


def build_holistic_context_model(
    path: Path,
    lang: LangRuntimeContract,
    state: StateModel,
    files: list[str] | None = None,
) -> HolisticContext:
    """Gather holistic context and return a typed context contract."""
    selected_files = select_holistic_files(path, lang, files)

    already_cached = is_file_cache_enabled()
    if not already_cached:
        enable_file_cache()
    try:
        return _build_holistic_context_inner(selected_files, lang, state)
    finally:
        if not already_cached:
            disable_file_cache()


def _build_holistic_context_inner(
    files: list[str], lang: LangRuntimeContract, state: StateModel
) -> HolisticContext:
    """Inner holistic context builder (runs with file cache enabled)."""
    file_contents = _read_file_contents(files)
    allowed_rel_files = {
        canonical
        for filepath in files
        if (canonical := canonical_project_path(filepath)) is not None
    }

    context = HolisticContext(
        architecture=_architecture_context(lang, file_contents),
        coupling=_coupling_context(file_contents),
        conventions={
            "naming_by_directory": _naming_conventions_context(file_contents),
            "sibling_behavior": _sibling_behavior_context(
                file_contents,
                hook=getattr(lang, "review_sibling_imports_fn", None),
            ),
        },
        errors={
            "strategy_by_directory": _error_strategy_context(file_contents),
        },
        abstractions=_abstractions_context(
            file_contents,
            hook=getattr(lang, "review_abstraction_signals_fn", None),
        ),
        dependencies=_dependencies_context(state, allowed_files=allowed_rel_files),
        testing=_testing_context(
            lang,
            state,
            file_contents,
            allowed_files=allowed_rel_files,
        ),
        api_surface=_api_surface_context(lang, file_contents),
        structure=compute_structure_context(file_contents, lang),
    )

    auth_ctx = gather_auth_context(file_contents, rel_fn=rel_to_project)
    if auth_ctx:
        context.authorization = auth_ctx

    ai_debt = gather_ai_debt_signals(file_contents, rel_fn=rel_to_project)
    if ai_debt.get("file_signals"):
        context.ai_debt_signals = ai_debt

    migration = gather_migration_signals(
        file_contents, cast(MigrationLangConfig, lang), rel_fn=rel_to_project
    )
    if migration:
        context.migration_signals = migration

    context.codebase_stats = _codebase_stats(file_contents)

    evidence = gather_mechanical_evidence(state, allowed_files=allowed_rel_files)
    if evidence:
        context.scan_evidence = evidence
        _enrich_sections_from_evidence(context, evidence)

    context.normalize_sections(strict=True)
    return context


def _enrich_sections_from_evidence(
    context: HolisticContext, evidence: dict
) -> None:
    """Merge mechanical evidence into existing holistic context sections."""
    if "complexity_hotspots" in evidence:
        context.abstractions["complexity_hotspots"] = evidence["complexity_hotspots"]
    if "error_hotspots" in evidence:
        context.errors["exception_hotspots"] = evidence["error_hotspots"]
    if "mutable_globals" in evidence:
        context.errors["mutable_globals"] = evidence["mutable_globals"]
    if "boundary_violations" in evidence:
        context.coupling["boundary_violations"] = evidence["boundary_violations"]
    if "deferred_import_density" in evidence:
        context.dependencies["deferred_import_density"] = evidence["deferred_import_density"]
    if "duplicate_clusters" in evidence:
        context.conventions["duplicate_clusters"] = evidence["duplicate_clusters"]
    if "naming_drift" in evidence:
        context.conventions["naming_drift"] = evidence["naming_drift"]
    if "flat_dir_issues" in evidence:
        context.structure["flat_dir_issues"] = evidence["flat_dir_issues"]
