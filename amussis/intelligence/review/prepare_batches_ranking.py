"""Per-dimension evidence ranking over the shared family pool.

Families serve several dimensions from one collector, so every dimension in
a family used to receive the identical ordered list. This module reranks
*within* that pool at the single attach choke point: no file enters the
pool here and no file leaves except through the caller's quota. Each
scoring function below is justified by the dimension's own rubric
(``review_data`` ``look_for`` entries), reading only signal shapes the
holistic context already carries.

The sort is total and deterministic: score descending, original pool
position ascending, path ascending. A dimension with no scoring function
returns the pool in collector order (never worse than family order).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from amussis.intelligence.review._context.models import HolisticContext

ScoreFn = Callable[[str, Any], float]



from .prepare_batches_ranking_helpers import (
    _complexity_scores,
    _exclusivity,
    _items,
    _num,
    _paths,
    _signal_density,
)

def _add_file_entry_scores(
    score: float,
    section: Mapping[str, Any],
    key: str,
    path: str,
    base: float,
    field: str | None = None,
    scale: float = 1.0,
) -> float:
    for entry in _items(section, key):
        if entry.get("file") == path:
            award = base
            if field is not None:
                award += _num(entry.get(field)) * scale
            score += award
    return score


def _add_one_impl_interface_score(
    score: float, section: Mapping[str, Any], path: str
) -> float:
    for entry in _items(section, "one_impl_interfaces"):
        if path in (entry.get("declared_in") or []) or path in (
            entry.get("implemented_in") or []
        ):
            score += 9.0
    return score


def _score_abstraction_fitness(path: str, ctx: HolisticContext) -> float:
    """Rubric: pass-through wrappers, one-impl interfaces, util dumping
    grounds, wide option bags, delegation-heavy classes, facades."""
    abstractions = ctx.abstractions
    score = 0.0
    score = _add_file_entry_scores(
        score, abstractions, "pass_through_wrappers", path, 10.0, "count"
    )
    score = _add_one_impl_interface_score(score, abstractions, path)
    score = _add_file_entry_scores(score, abstractions, "util_files", path, 8.0)
    score = _add_file_entry_scores(
        score, abstractions, "wide_param_bags", path, 8.0, "wide_functions"
    )
    score = _add_file_entry_scores(
        score,
        abstractions,
        "delegation_heavy_classes",
        path,
        8.0,
        "delegation_ratio",
        10.0,
    )
    score = _add_file_entry_scores(
        score, abstractions, "facade_modules", path, 8.0, "re_export_ratio", 10.0
    )
    score = _add_file_entry_scores(
        score, abstractions, "indirection_hotspots", path, 4.0, "max_chain_depth"
    )
    return score


def _score_type_safety(path: str, ctx: HolisticContext) -> float:
    """Rubric: annotations lying about runtime, TypedDict promises the code
    does not trust, enum bypasses, parallel type definitions, dict/Any params
    where a specific type exists."""
    score = 0.0
    for entry in _items(ctx.abstractions, "typed_dict_violations"):
        if entry.get("file") == path:
            score += 12.0 + _num(entry.get("count"))
    enum_files = {
        str(entry.get("file", ""))
        for entry in _items(ctx.abstractions, "enum_bypass_patterns")
    }
    if path in enum_files:
        score += 10.0
    for entry in _items(ctx.abstractions, "type_shape_clusters"):
        files = entry.get("files", [])
        if isinstance(files, list) and path in files:
            score += 9.0 + _num(entry.get("type_count"))
    dict_any = {
        str(entry.get("file", ""))
        for entry in _items(ctx.abstractions, "dict_any_annotations")
    }
    if path in dict_any:
        score += 8.0
    return score


def _score_contract_coherence(path: str, ctx: HolisticContext) -> float:
    """Rubric: return/signature/docstring divergence, getter-name mutation,
    module-level API inconsistency, broken error contracts.

    Own-signal first, borrowed terms as tiebreaks only. The previous form
    (``type_safety + 0.5 * abstraction_fitness``) made this dimension a
    blend of two siblings, so on a large pool it received the identical
    evidence to abstraction_fitness (measured Jaccard 1.000). Contract
    signals in the context today: error-contract heats in ``errors``
    (exception hotspots, kept above error_consistency's density terms so
    a broken-contract file never ranks below a wrapper), API
    definition-file ownership in ``api_surface`` (the module-level
    surface whose exports can diverge), and TypedDict promise
    violations in ``abstractions`` at *below* type_safety's weight (the
    return lies about its declared shape — a contract defect too, but
    cloning type_safety's primary signal at full weight reproduced the
    collapse against that sibling). The borrowed abstraction term
    survives only as a small tiebreak. Hotspot entries carry ``total``
    (per-smell counts fold into it in the error cluster builder), with
    ``count`` accepted for synthetic contexts.
    """
    score = 0.0
    for entry in _items(ctx.errors, "exception_hotspots"):
        if entry.get("file") == path:
            score += 16.0 + _num(entry.get("total", entry.get("count")))
    for entry in _items(ctx.abstractions, "typed_dict_violations"):
        if entry.get("file") == path:
            score += 6.0 + _num(entry.get("count")) * 0.5
    if path in _paths(ctx.api_surface, "definition_files"):
        score += 4.0
    return score + _score_abstraction_fitness(path, ctx) * 0.1


def _score_logic_clarity(path: str, ctx: HolisticContext) -> float:
    """Rubric: branches that do not branch, dead paths, constant conditions,
    redundant checks, conditions that simplify. Dead-code membership is the
    named dead-path signal; monster functions and cyclomatic hotspots
    (branch-heavy bodies) follow; detector breadth and composite pressure
    break remaining ties at small weight so this dimension does not simply
    mirror low_level_elegance's complexity-first order."""
    score = 0.0
    for entry in _items(ctx.scan_evidence, "dead_code"):
        if entry.get("file") == path:
            score += 14.0
            break
    for section in (ctx.abstractions, ctx.scan_evidence):
        for entry in _items(section, "complexity_hotspots"):
            if entry.get("file") == path:
                score += (
                    _num(entry.get("cyclomatic_hotspots")) * 10.0
                    + _num(entry.get("monster_functions")) * 6.0
                    + _num(entry.get("complexity_score")) * 0.02
                )
                break
    return score + _signal_density(ctx).get(path, 0.0) * 0.25


def _score_low_level_elegance(path: str, ctx: HolisticContext) -> float:
    """Rubric: direct control flow, explicit local mutation, precise
    edge-case handling inside one function/class. Composite complexity
    (loc/100 + complexity + components*3 + monsters*10) is the internals
    pressure signal; detector breadth is secondary. Deliberately distinct
    from logic_clarity's breadth-first weighting so the two dimensions —
    the only same-family pair that can still collide byte-for-byte — rank
    on different evidence."""
    complexity = _complexity_scores(ctx).get(path, 0.0)
    return complexity * 0.1 + _signal_density(ctx).get(path, 0.0) * 0.5


def _sibling_outlier_award(outlier: object, path: str) -> float:
    if not isinstance(outlier, Mapping) or outlier.get("file") != path:
        return 0.0
    return 10.0 + len(outlier.get("missing", []) or [])


def _add_sibling_outlier_scores(
    score: float, ctx: HolisticContext, path: str
) -> float:
    sibling = ctx.conventions.get("sibling_behavior", {})
    if not isinstance(sibling, Mapping):
        return score
    for dim_info in sibling.values():
        if not isinstance(dim_info, Mapping):
            continue
        for outlier in dim_info.get("outliers", []) or []:
            score += _sibling_outlier_award(outlier, path)
    return score


def _naming_drift_profile_names(
    ctx: HolisticContext, directory: str
) -> list[Any] | None:
    profiles = ctx.structure.get("directory_profiles", {})
    if not isinstance(profiles, Mapping):
        return None
    profile = profiles.get(directory)
    if not isinstance(profile, Mapping):
        return None
    names = profile.get("files", [])
    return names if isinstance(names, list) else None


def _add_naming_drift_entry_scores(
    score: float, ctx: HolisticContext, entry: object, path: str
) -> float:
    if not isinstance(entry, Mapping):
        return score
    directory = str(entry.get("directory", ""))
    names = _naming_drift_profile_names(ctx, directory)
    if names is None:
        return score
    base = directory.rstrip("/")
    for fname in names:
        if isinstance(fname, str) and (
            f"{base}/{fname}" == path or fname == path.rsplit("/", 1)[-1]
        ):
            score += 8.0
    return score


def _add_naming_drift_scores(
    score: float, ctx: HolisticContext, path: str
) -> float:
    files = ctx.conventions.get("naming_drift", [])
    if isinstance(files, list):
        for entry in files:
            score = _add_naming_drift_entry_scores(score, ctx, entry, path)
    return score


def _score_naming_quality(path: str, ctx: HolisticContext) -> float:
    """Rubric: vocabulary divergence from codebase norms, name/behaviour
    mismatch. Naming-drift directories and sibling outliers are the signal;
    a drift-directory representative outranks a duplicate-cluster file."""
    score = _add_sibling_outlier_scores(0.0, ctx, path)
    return _add_naming_drift_scores(score, ctx, path)


def _score_error_consistency(path: str, ctx: HolisticContext) -> float:
    """Rubric: mixed error strategies, context lost at boundaries, swallowing.
    Exception hotspots in mixed-strategy directories come first. Mixedness is
    the *within-directory* diversity (strategy-kind count), never the
    directory's absolute path depth: both ``src/pkg`` and ``lib/pkg``
    representatives must survive the quota when their directories are
    equally mixed."""
    score = 0.0
    for entry in _items(ctx.errors, "exception_hotspots"):
        if entry.get("file") == path:
            # Hotspot entries carry 'total' (see _build_error_hotspots);
            # 'count' is accepted for synthetic contexts.
            score += 12.0 + _num(entry.get("total", entry.get("count")))
    strategies = ctx.errors.get("strategy_by_directory", {})
    if isinstance(strategies, Mapping):
        parent = path.rsplit("/", 1)[0] if "/" in path else "."
        for dir_key in (parent, f"{parent}/"):
            dir_entry = strategies.get(dir_key)
            if isinstance(dir_entry, Mapping):
                score += float(len(dir_entry))
    return score


def _score_convention_outlier(path: str, ctx: HolisticContext) -> float:
    """Rubric: style islands, sibling protocol drift, mixed export patterns.
    Sibling outliers first (behavioural drift), then duplicate-cluster
    representatives (copy-paste islands)."""
    score = _score_naming_quality(path, ctx)
    for entry in _items(ctx.conventions, "duplicate_clusters"):
        files = entry.get("files", [])
        if isinstance(files, list) and path in files:
            score += 6.0
    return score


def _score_ai_generated_debt(path: str, ctx: HolisticContext) -> float:
    """Rubric: restating comments, boilerplate, defensive overengineering.
    The ai_debt file_signals ratio *is* the hallmark density; pass-through
    wrappers are named verbatim in the rubric."""
    score = 0.0
    signals = ctx.ai_debt_signals.get("file_signals", {})
    if isinstance(signals, Mapping):
        entry = signals.get(path)
        if isinstance(entry, Mapping):
            score += 12.0 + _num(entry.get("ratio")) * 10.0 + _num(entry.get("count"))
    for entry in _items(ctx.abstractions, "pass_through_wrappers"):
        if entry.get("file") == path:
            score += 4.0 + _num(entry.get("count")) * 0.5
    return score


def _add_deprecated_marker_score(
    score: float, ctx: HolisticContext, path: str
) -> float:
    deprecated = ctx.migration_signals.get("deprecated_markers", {})
    if isinstance(deprecated, Mapping):
        files = deprecated.get("files", {})
        if isinstance(files, Mapping) and path in files:
            score += 12.0 + _num(files.get(path))
    return score


def _add_migration_todo_scores(
    score: float, ctx: HolisticContext, path: str
) -> float:
    for entry in ctx.migration_signals.get("migration_todos", []) or []:
        if isinstance(entry, Mapping) and entry.get("file") == path:
            score += 8.0
    return score


def _add_ai_debt_presence_score(
    score: float, ctx: HolisticContext, path: str
) -> float:
    signals = ctx.ai_debt_signals.get("file_signals", {})
    if isinstance(signals, Mapping) and path in signals:
        score += 2.0
    return score


def _score_incomplete_migration(path: str, ctx: HolisticContext) -> float:
    """Rubric: deprecated-but-called symbols, stale migration TODOs, old/new
    coexistence. Deprecated markers outrank TODO references."""
    score = _add_deprecated_marker_score(0.0, ctx, path)
    score = _add_migration_todo_scores(score, ctx, path)
    return _add_ai_debt_presence_score(score, ctx, path)



from .prepare_batches_ranking_scores import (
    _score_dependency_health,
    _score_high_level_elegance,
    _score_package_organization,
    _score_design_coherence,
    _score_initialization_coupling,
    _score_test_strategy,
    _score_api_surface_coherence,
    _score_mid_level_elegance,
    _score_cross_module_architecture,
    _score_authorization_consistency,
)


_DIMENSION_RANKERS: dict[str, ScoreFn] = {
    "abstraction_fitness": _score_abstraction_fitness,
    "contract_coherence": _score_contract_coherence,
    "dependency_health": _score_dependency_health,
    "logic_clarity": _score_logic_clarity,
    "low_level_elegance": _score_low_level_elegance,
    "type_safety": _score_type_safety,
    "convention_outlier": _score_convention_outlier,
    "error_consistency": _score_error_consistency,
    "naming_quality": _score_naming_quality,
    "ai_generated_debt": _score_ai_generated_debt,
    "incomplete_migration": _score_incomplete_migration,
    "high_level_elegance": _score_high_level_elegance,
    "package_organization": _score_package_organization,
    "design_coherence": _score_design_coherence,
    "initialization_coupling": _score_initialization_coupling,
    "test_strategy": _score_test_strategy,
    "api_surface_coherence": _score_api_surface_coherence,
    "mid_level_elegance": _score_mid_level_elegance,
    "cross_module_architecture": _score_cross_module_architecture,
    "authorization_consistency": _score_authorization_consistency,
}


def rank_evidence_for_dimension(
    dimension: str,
    files: list[str],
    ctx: HolisticContext,
) -> list[str]:
    """Rerank *files* for *dimension*; identity order when unmapped.

    Stable and total: score descending, then original pool position, then
    path. Scores are read from ctx signal sections only — a file absent from
    every scored signal keeps its collector position at score 0.
    """
    scorer = _DIMENSION_RANKERS.get(dimension)
    if scorer is None or len(files) <= 1:
        return list(files)
    scored: list[tuple[float, int, str]] = []
    for position, path in enumerate(files):
        try:
            value = float(scorer(path, ctx))
        except Exception:  # noqa: BLE001 - a bad signal must not break prepare
            value = 0.0
        if value != value or value in (float("inf"), float("-inf")):
            value = 0.0
        # Exclusivity discount: a file whose primary signals belong to
        # other dimensions is deprioritised below files with no strong
        # signal at all (score 0), so quota keeps dimension-own evidence
        # and quiet representatives instead of one shared hot core. A file
        # carrying this dimension's own signal keeps its full score.
        if value <= 0.0:
            value = -_exclusivity(ctx, path)
        scored.append((-value, position, path))
    scored.sort()
    return _spread_equal_scores(scored)


def _path_parent(path: str) -> str:
    return path.rsplit("/", 1)[0] if "/" in path else "."


def _equal_score_run_end(
    scored: list[tuple[float, int, str]], start: int
) -> int:
    end = start + 1
    total = len(scored)
    while end < total and scored[end][0] == scored[start][0]:
        end += 1
    return end


def _interleave_run_by_directory(
    run: list[tuple[float, int, str]]
) -> list[str]:
    by_dir: dict[str, list[str]] = {}
    for _neg, _pos, path in run:
        by_dir.setdefault(_path_parent(path), []).append(path)
    ordered: list[str] = []
    depth = 0
    while len(ordered) < len(run):
        progressed = False
        for parent in sorted(by_dir):
            files = by_dir[parent]
            if depth < len(files):
                ordered.append(files[depth])
                progressed = True
        if not progressed:
            break
        depth += 1
    return ordered


def _spread_equal_scores(scored: list[tuple[float, int, str]]) -> list[str]:
    """Interleave directories within each equal-score run only.

    The quota keeps a prefix; when the prefix boundary cuts through a run
    of equal-scored files from one directory, later directories lose their
    only representative (the nested-mixed-strategy contract case). Within
    each run of equal score (order decided by position alone), interleave
    one file per parent directory per round (directories sorted, files in
    ranked order within the run), so every directory in the run keeps a
    representative in any prefix that reaches the run. Strictly higher
    scored files always precede the whole run; lower scored files always
    follow it — spreading never crosses a score boundary.
    """
    if len(scored) < 3:
        return [path for _neg, _pos, path in scored]
    out: list[str] = []
    index = 0
    total = len(scored)
    while index < total:
        end = _equal_score_run_end(scored, index)
        run = scored[index:end]
        if len(run) < 3 or len(
            {_path_parent(p) for _n, _i, p in run}
        ) < 2:
            out.extend(path for _neg, _pos, path in run)
        else:
            out.extend(_interleave_run_by_directory(run))
        index = end
    return out


__all__ = ["rank_evidence_for_dimension"]
