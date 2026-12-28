"""Second half of the per-dimension ranking scorers.

Split from ``prepare_batches_ranking`` for the module-size ratchet;
``prepare_batches_ranking`` remains the facade re-exporting
``rank_evidence_for_dimension``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from .prepare_batches_ranking_helpers import (
    _complexity_scores,
    _items,
    _num,
    _paths,
    _signal_density,
)

if TYPE_CHECKING:
    from amussis.intelligence.review._context.models import HolisticContext


def _parent_directory(path: str) -> str:
    return path.rsplit("/", 1)[0] if "/" in path else "."


def _edge_endpoints(edge: object) -> tuple[str, str] | None:
    if not isinstance(edge, str) or " → " not in edge:
        return None
    left, right = edge.split(" → ", 1)
    return left, right


def _cyclic_directory_roots(coupling: object) -> set[str]:
    cyclic_dirs: set[str] = set()
    if not isinstance(coupling, Mapping):
        return cyclic_dirs
    for edge in coupling:
        endpoints = _edge_endpoints(edge)
        if endpoints is None:
            continue
        left, right = endpoints
        if f"{right} → {left}" in coupling:
            cyclic_dirs.update((left, right))
    return cyclic_dirs


def _add_directory_profile_scores(
    score: float, parent: str, profiles: object
) -> float:
    if not isinstance(profiles, Mapping):
        return score
    for dir_key in (parent, f"{parent}/"):
        profile = profiles.get(dir_key)
        if isinstance(profile, Mapping):
            score += _num(profile.get("file_count")) * 0.1
    return score


def _add_peripheral_root_score(
    score: float, path: str, structure: Mapping[str, Any]
) -> float:
    for entry in _items(structure, "root_files"):
        if entry.get("file") == path and entry.get("role") == "peripheral":
            score += 6.0
    return score


def _score_high_level_elegance(path: str, ctx: HolisticContext) -> float:
    """Rubric: top-level decomposition, predictable ownership boundaries,
    small consistent public surface. Coupling-cycle representatives first,
    then large-directory representatives, then peripheral roots."""
    score = 0.0
    profiles = ctx.structure.get("directory_profiles", {})
    coupling = ctx.structure.get("coupling_matrix", {})
    cyclic_dirs = _cyclic_directory_roots(coupling)
    parent = _parent_directory(path)
    if parent in cyclic_dirs or f"{parent}/" in cyclic_dirs:
        score += 12.0
    score = _add_directory_profile_scores(score, parent, profiles)
    return _add_peripheral_root_score(score, path, ctx.structure)


def _add_flat_dir_scores(
    score: float, path: str, structure: Mapping[str, Any]
) -> float:
    flat_issues = structure.get("flat_dir_issues", []) or []
    parent = _parent_directory(path)
    for entry in flat_issues:
        if not isinstance(entry, Mapping):
            continue
        directory = str(entry.get("directory", ""))
        if directory.rstrip("/") == parent or directory == path:
            score += 12.0
    return score


def _add_root_file_scores(
    score: float, path: str, structure: Mapping[str, Any]
) -> float:
    for entry in _items(structure, "root_files"):
        if entry.get("file") == path:
            score += 10.0 - _num(entry.get("fan_in")) * 0.5
            if entry.get("role") == "peripheral":
                score += 4.0
    return score


def _add_reciprocal_coupling_scores(
    score: float, path: str, structure: Mapping[str, Any]
) -> float:
    coupling = structure.get("coupling_matrix", {})
    if not isinstance(coupling, Mapping):
        return score
    parent = _parent_directory(path)
    for edge in coupling:
        endpoints = _edge_endpoints(edge)
        if endpoints is None:
            continue
        left, right = endpoints
        if parent not in (left, right) and f"{parent}/" not in (left, right):
            continue
        if f"{right} → {left}" in coupling:
            score += 8.0
            break
    return score


def _score_package_organization(path: str, ctx: HolisticContext) -> float:
    """Rubric: straggler roots (low fan-in), flat-directory overload,
    reciprocal coupling edges. Flat-dir membership outranks size; roots with
    low fan-in outrank core roots."""
    score = 0.0
    score = _add_flat_dir_scores(score, path, ctx.structure)
    score = _add_root_file_scores(score, path, ctx.structure)
    return _add_reciprocal_coupling_scores(score, path, ctx.structure)


def _score_design_coherence(path: str, ctx: HolisticContext) -> float:
    """Rubric: functions doing too many things, many related params together,
    files accumulating issues across dimensions, deep nesting. Wide param
    bags and composite complexity are the named signals; detector breadth
    says a file accumulates issues broadly. Deliberately NOT module-level
    I/O or mutable globals — those are initialization_coupling's rubric,
    and sharing them made this pair set-identical."""
    score = 0.0
    for entry in _items(ctx.abstractions, "wide_param_bags"):
        if entry.get("file") == path:
            score += 10.0 + _num(entry.get("wide_functions"))
    return (
        score
        + _complexity_scores(ctx).get(path, 0.0) * 0.1
        + _signal_density(ctx).get(path, 0.0) * 0.5
    )


def _matching_score(
    section: Mapping[str, Any],
    key: str,
    path: str,
    weight: Callable[[Mapping[str, Any]], float],
) -> float:
    total = 0.0
    for entry in _items(section, key):
        if entry.get("file") == path:
            total += weight(entry)
    return total


def _score_initialization_coupling(path: str, ctx: HolisticContext) -> float:
    """Rubric: import-time side effects, module-level I/O, global singletons.
    Module-level I/O is the direct signal; mutable globals second."""
    score = _matching_score(
        ctx.coupling,
        "module_level_io",
        path,
        lambda _entry: 12.0,
    )
    score += _matching_score(
        ctx.scan_evidence,
        "mutable_globals",
        path,
        lambda entry: 10.0 + _num(entry.get("count")),
    )
    score += _matching_score(
        ctx.errors,
        "mutable_globals",
        path,
        lambda _entry: 10.0,
    )
    return score


def _score_test_strategy(path: str, ctx: HolisticContext) -> float:
    """Rubric: critical paths with zero coverage (high-importer files),
    test-production coupling. Critical-untested outranks test files."""
    score = 0.0
    for entry in _items(ctx.testing, "critical_untested"):
        if entry.get("file") == path:
            score += 12.0 + _num(entry.get("importers"))
    if path in _paths(ctx.testing, "test_files"):
        score += 4.0
    return score


def _score_api_surface_coherence(path: str, ctx: HolisticContext) -> float:
    """Rubric: inconsistent API shapes, mixed sync/async, overloaded
    interfaces, public functions with >5 parameters. Sync/async mix is the
    named signal; wide param bags second; definition files last."""
    score = 0.0
    if path in _paths(ctx.api_surface, "sync_async_mix"):
        score += 12.0
    for entry in _items(ctx.abstractions, "wide_param_bags"):
        if entry.get("file") == path:
            score += 8.0 + _num(entry.get("wide_functions"))
    if path in _paths(ctx.api_surface, "definition_files"):
        score += 2.0
    return score


def _score_mid_level_elegance(path: str, ctx: HolisticContext) -> float:
    """Rubric: handoffs across boundaries — explicit minimal I/O, one obvious
    translation place, predictable lifecycle propagation. Boundary
    violations and module-level I/O are the seam signals."""
    score = _matching_score(
        ctx.coupling,
        "boundary_violations",
        path,
        lambda _entry: 12.0,
    )
    score += _matching_score(
        ctx.coupling,
        "module_level_io",
        path,
        lambda _entry: 8.0,
    )
    score += _matching_score(
        ctx.abstractions,
        "pass_through_wrappers",
        path,
        lambda entry: 4.0 + _num(entry.get("count")) * 0.5,
    )
    return score


def _score_cross_module_architecture(path: str, ctx: HolisticContext) -> float:
    """Rubric: direction violations, cycles/hubs, shared mutable state,
    disproportionate subsystem size."""
    score = _score_dependency_health(path, ctx)
    for entry in _items(ctx.architecture, "god_modules"):
        if entry.get("file") == path:
            score += _num(entry.get("importers")) * 0.5
    for entry in _items(ctx.scan_evidence, "mutable_globals"):
        if entry.get("file") == path:
            score += 6.0
    return score


def _add_route_auth_score(
    score: float, path: str, authorization: Mapping[str, Any]
) -> float:
    coverage = authorization.get("route_auth_coverage", {})
    if not isinstance(coverage, Mapping):
        return score
    info = coverage.get(path)
    if not isinstance(info, Mapping):
        return score
    if _num(info.get("without_auth")) > 0:
        score += 20.0 + _num(info.get("without_auth")) * 2.0
    elif _num(info.get("with_auth")) > 0:
        score += 8.0
    return score


def _add_rls_coverage_scores(
    score: float, path: str, authorization: Mapping[str, Any]
) -> float:
    rls = authorization.get("rls_coverage", {})
    if not isinstance(rls, Mapping):
        return score
    files = rls.get("files", {})
    if not isinstance(files, Mapping):
        return score
    for table_files in files.values():
        if isinstance(table_files, list) and path in table_files:
            score += 12.0
    return score


def _add_auth_pattern_scores(
    score: float, path: str, authorization: Mapping[str, Any]
) -> float:
    for key in ("auth_guard_patterns", "auth_usage_patterns", "auth_patterns"):
        patterns = authorization.get(key, {})
        if isinstance(patterns, Mapping) and path in patterns:
            score += _num(patterns.get(path)) * 0.5
    return score


def _score_authorization_consistency(path: str, ctx: HolisticContext) -> float:
    """Rubric: sibling inconsistency. Gap files (without_auth > 0) outrank
    guarded siblings; RLS-gap files and service-role files next; files with
    only incidental auth-pattern mentions last."""
    score = 0.0
    score = _add_route_auth_score(score, path, ctx.authorization)
    score = _add_rls_coverage_scores(score, path, ctx.authorization)
    if path in (ctx.authorization.get("service_role_usage", []) or []):
        score += 10.0
    return _add_auth_pattern_scores(score, path, ctx.authorization)


def _add_deferred_import_score(
    score: float, path: str, dependencies: Mapping[str, Any]
) -> float:
    for entry in _items(dependencies, "deferred_import_density"):
        if entry.get("file") == path:
            score += 12.0 + _num(entry.get("count", entry.get("density")))
    return score


def _add_cycle_summary_score(
    score: float, path: str, dependencies: Mapping[str, Any]
) -> float:
    for summary in dependencies.get("cycle_summaries", []) or []:
        if isinstance(summary, str) and path in summary.split():
            score += 12.0
    return score


def _add_god_module_score(
    score: float, path: str, architecture: Mapping[str, Any]
) -> float:
    for entry in _items(architecture, "god_modules"):
        if entry.get("file") == path:
            score += _num(entry.get("importers"))
    return score


def _add_boundary_violation_score(
    score: float, path: str, coupling: Mapping[str, Any]
) -> float:
    for entry in _items(coupling, "boundary_violations"):
        if entry.get("file") == path:
            score += 6.0
    return score


def _score_dependency_health(path: str, ctx: HolisticContext) -> float:
    """Rubric: cycles in the import graph, hub modules, deferred imports
    hiding direction. Deferred-import density is the cycle proxy; god-module
    fan-in is the blast-radius signal."""
    score = 0.0
    score = _add_deferred_import_score(score, path, ctx.dependencies)
    score = _add_cycle_summary_score(score, path, ctx.dependencies)
    score = _add_god_module_score(score, path, ctx.architecture)
    return _add_boundary_violation_score(score, path, ctx.coupling)

