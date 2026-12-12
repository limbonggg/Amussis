"""Second half of the per-dimension ranking scorers.

Split from ``prepare_batches_ranking`` for the module-size ratchet;
``prepare_batches_ranking`` remains the facade re-exporting
``rank_evidence_for_dimension``.
"""

from __future__ import annotations

from collections.abc import Mapping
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


def _score_high_level_elegance(path: str, ctx: HolisticContext) -> float:
    """Rubric: top-level decomposition, predictable ownership boundaries,
    small consistent public surface. Coupling-cycle representatives first,
    then large-directory representatives, then peripheral roots."""
    score = 0.0
    profiles = ctx.structure.get("directory_profiles", {})
    coupling = ctx.structure.get("coupling_matrix", {})
    cyclic_dirs: set[str] = set()
    if isinstance(coupling, Mapping):
        for edge in coupling:
            if isinstance(edge, str) and " → " in edge:
                left, right = edge.split(" → ", 1)
                if f"{right} → {left}" in coupling:
                    cyclic_dirs.update((left, right))
    parent = path.rsplit("/", 1)[0] if "/" in path else "."
    if parent in cyclic_dirs or f"{parent}/" in cyclic_dirs:
        score += 12.0
    if isinstance(profiles, Mapping):
        for dir_key in (parent, f"{parent}/"):
            profile = profiles.get(dir_key)
            if isinstance(profile, Mapping):
                score += _num(profile.get("file_count")) * 0.1
    for entry in _items(ctx.structure, "root_files"):
        if entry.get("file") == path and entry.get("role") == "peripheral":
            score += 6.0
    return score


def _score_package_organization(path: str, ctx: HolisticContext) -> float:
    """Rubric: straggler roots (low fan-in), flat-directory overload,
    reciprocal coupling edges. Flat-dir membership outranks size; roots with
    low fan-in outrank core roots."""
    score = 0.0
    for entry in ctx.structure.get("flat_dir_issues", []) or []:
        if not isinstance(entry, Mapping):
            continue
        directory = str(entry.get("directory", ""))
        parent = path.rsplit("/", 1)[0] if "/" in path else "."
        if directory.rstrip("/") == parent or directory == path:
            score += 12.0
    for entry in _items(ctx.structure, "root_files"):
        if entry.get("file") == path:
            score += 10.0 - _num(entry.get("fan_in")) * 0.5
            if entry.get("role") == "peripheral":
                score += 4.0
    coupling = ctx.structure.get("coupling_matrix", {})
    if isinstance(coupling, Mapping):
        parent = path.rsplit("/", 1)[0] if "/" in path else "."
        for edge in coupling:
            if isinstance(edge, str) and " → " in edge:
                left, right = edge.split(" → ", 1)
                if parent in (left, right) or f"{parent}/" in (left, right):
                    if f"{right} → {left}" in coupling:
                        score += 8.0
                        break
    return score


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


def _score_initialization_coupling(path: str, ctx: HolisticContext) -> float:
    """Rubric: import-time side effects, module-level I/O, global singletons.
    Module-level I/O is the direct signal; mutable globals second."""
    score = 0.0
    for entry in _items(ctx.coupling, "module_level_io"):
        if entry.get("file") == path:
            score += 12.0
    for entry in _items(ctx.scan_evidence, "mutable_globals"):
        if entry.get("file") == path:
            score += 10.0 + _num(entry.get("count"))
    for entry in _items(ctx.errors, "mutable_globals"):
        if entry.get("file") == path:
            score += 10.0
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
    score = 0.0
    for entry in _items(ctx.coupling, "boundary_violations"):
        if entry.get("file") == path:
            score += 12.0
    for entry in _items(ctx.coupling, "module_level_io"):
        if entry.get("file") == path:
            score += 8.0
    for entry in _items(ctx.abstractions, "pass_through_wrappers"):
        if entry.get("file") == path:
            score += 4.0 + _num(entry.get("count")) * 0.5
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


def _score_authorization_consistency(path: str, ctx: HolisticContext) -> float:
    """Rubric: sibling inconsistency. Gap files (without_auth > 0) outrank
    guarded siblings; RLS-gap files and service-role files next; files with
    only incidental auth-pattern mentions last."""
    score = 0.0
    coverage = ctx.authorization.get("route_auth_coverage", {})
    if isinstance(coverage, Mapping):
        info = coverage.get(path)
        if isinstance(info, Mapping):
            if _num(info.get("without_auth")) > 0:
                score += 20.0 + _num(info.get("without_auth")) * 2.0
            elif _num(info.get("with_auth")) > 0:
                score += 8.0
    rls = ctx.authorization.get("rls_coverage", {})
    if isinstance(rls, Mapping):
        files = rls.get("files", {})
        if isinstance(files, Mapping):
            for table_files in files.values():
                if isinstance(table_files, list) and path in table_files:
                    score += 12.0
    if path in (ctx.authorization.get("service_role_usage", []) or []):
        score += 10.0
    for key in ("auth_guard_patterns", "auth_usage_patterns", "auth_patterns"):
        patterns = ctx.authorization.get(key, {})
        if isinstance(patterns, Mapping) and path in patterns:
            score += _num(patterns.get(path)) * 0.5
    return score




def _score_dependency_health(path: str, ctx: HolisticContext) -> float:
    """Rubric: cycles in the import graph, hub modules, deferred imports
    hiding direction. Deferred-import density is the cycle proxy; god-module
    fan-in is the blast-radius signal."""
    score = 0.0
    for entry in _items(ctx.dependencies, "deferred_import_density"):
        if entry.get("file") == path:
            score += 12.0 + _num(entry.get("count", entry.get("density")))
    for summary in ctx.dependencies.get("cycle_summaries", []) or []:
        if isinstance(summary, str) and path in summary.split():
            score += 12.0
    for entry in _items(ctx.architecture, "god_modules"):
        if entry.get("file") == path:
            score += _num(entry.get("importers"))
    for entry in _items(ctx.coupling, "boundary_violations"):
        if entry.get("file") == path:
            score += 6.0
    return score

