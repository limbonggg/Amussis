"""Collector helpers for org/state/auth/migration dimensions."""

from __future__ import annotations

from amussis.intelligence.review._context.models import HolisticContext
from amussis.intelligence.review.context_signals.auth import is_auth_runtime_path

from .prepare_batches_core import _collect_unique_files, _representative_files_for_directory

_AUTH_SIBLING_PER_DIRECTORY_LIMIT = 2
_AUTH_SIBLING_PER_MODULE_LIMIT = 1


def _path_directory(rpath: str) -> str:
    if "/" not in rpath:
        return "."
    return rpath.rsplit("/", 1)[0]


def _path_module(rpath: str) -> str:
    stripped = rpath.lstrip("/")
    if not stripped:
        return ""
    return stripped.split("/", 1)[0]


def _to_int(value: object) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if not isinstance(value, (str, bytes, bytearray, float)):
        return 0
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _is_route_auth_entry(rpath: object, info: object) -> bool:
    return (
        isinstance(rpath, str)
        and isinstance(info, dict)
        and is_auth_runtime_path(rpath)
    )


def _collect_route_auth_entries(
    route_auth_coverage: object,
) -> tuple[list[dict], set[str], set[str], list[str]]:
    auth_files: list[dict] = []
    gap_directories: set[str] = set()
    gap_modules: set[str] = set()
    with_auth_routes: list[str] = []
    if not isinstance(route_auth_coverage, dict):
        return auth_files, gap_directories, gap_modules, with_auth_routes
    for rpath, info in sorted(route_auth_coverage.items()):
        if not _is_route_auth_entry(rpath, info):
            continue
        if _to_int(info.get("without_auth", 0)) > 0:
            auth_files.append({"file": rpath})
            gap_directories.add(_path_directory(rpath))
            gap_modules.add(_path_module(rpath))
            continue
        if _to_int(info.get("with_auth", 0)) > 0:
            with_auth_routes.append(rpath)
    return auth_files, gap_directories, gap_modules, with_auth_routes


def _claim_auth_sibling(
    counts: dict[str, int],
    key: str,
    gap_set: set[str],
    limit: int,
) -> bool:
    if key not in gap_set or counts.get(key, 0) >= limit:
        return False
    counts[key] = counts.get(key, 0) + 1
    return True


def _sibling_auth_entries(
    with_auth_routes: list[str],
    gap_directories: set[str],
    gap_modules: set[str],
) -> list[dict]:
    auth_files: list[dict] = []
    sibling_dir_counts: dict[str, int] = {}
    sibling_module_counts: dict[str, int] = {}
    for rpath in with_auth_routes:
        directory = _path_directory(rpath)
        module = _path_module(rpath)
        if _claim_auth_sibling(
            sibling_dir_counts,
            directory,
            gap_directories,
            _AUTH_SIBLING_PER_DIRECTORY_LIMIT,
        ):
            auth_files.append({"file": rpath})
            continue
        if _claim_auth_sibling(
            sibling_module_counts,
            module,
            gap_modules,
            _AUTH_SIBLING_PER_MODULE_LIMIT,
        ):
            auth_files.append({"file": rpath})
    return auth_files


def _service_role_auth_entries(auth_ctx: dict) -> list[dict]:
    entries: list[dict] = []
    for rpath in auth_ctx.get("service_role_usage", []):
        if isinstance(rpath, str) and is_auth_runtime_path(rpath):
            entries.append({"file": rpath})
    return entries


def _rls_auth_entries(auth_ctx: dict) -> list[dict]:
    rls_coverage = auth_ctx.get("rls_coverage", {})
    rls_files = rls_coverage.get("files", {})
    if not isinstance(rls_files, dict):
        return []
    entries: list[dict] = []
    for file_paths in rls_files.values():
        if not isinstance(file_paths, list):
            continue
        for filepath in file_paths:
            if isinstance(filepath, str) and is_auth_runtime_path(filepath):
                entries.append({"file": filepath})
    return entries


def _collect_auth_pattern_counts(auth_ctx: dict) -> dict[str, int]:
    pattern_counts: dict[str, int] = {}
    for key in ("auth_guard_patterns", "auth_patterns", "auth_usage_patterns"):
        section = auth_ctx.get(key, {})
        if not isinstance(section, dict):
            continue
        for rpath, count in section.items():
            if not isinstance(rpath, str):
                continue
            value = _to_int(count)
            if value > pattern_counts.get(rpath, 0):
                pattern_counts[rpath] = value
    return pattern_counts


def _pattern_auth_entries(auth_ctx: dict) -> list[dict]:
    """Auth-pattern fallback: strongest pattern-bearing files, still gated.

    A corpus without web routes (library, CLI, or service code) yields no route
    coverage, no service-role hits, and no RLS tables, yet files can still carry
    guard/lookup signals. The ``auth_patterns`` section (guard+usage counts per
    file) is the only evidence such a corpus can offer the authorization
    dimension, so pattern-bearing files enter here — strongest first, still
    gated by ``is_auth_runtime_path``. When the route/service/RLS signals
    already produced evidence, pattern files only append (never displace); when
    they produced nothing, patterns alone keep the list honest-nonempty.
    """
    pattern_counts = _collect_auth_pattern_counts(auth_ctx)
    entries: list[dict] = []
    for rpath, _count in sorted(
        pattern_counts.items(), key=lambda item: (-item[1], item[0])
    ):
        if is_auth_runtime_path(rpath):
            entries.append({"file": rpath})
    return entries


def _authorization_files(
    ctx: HolisticContext,
    *,
    max_files: int | None = None,
) -> list[str]:
    """Files relevant to authorization dimension."""
    auth_ctx = ctx.authorization
    route_auth_coverage = auth_ctx.get("route_auth_coverage", {})
    auth_files, gap_directories, gap_modules, with_auth_routes = (
        _collect_route_auth_entries(route_auth_coverage)
    )
    auth_files.extend(
        _sibling_auth_entries(with_auth_routes, gap_directories, gap_modules)
    )
    auth_files.extend(_service_role_auth_entries(auth_ctx))
    auth_files.extend(_rls_auth_entries(auth_ctx))
    auth_files.extend(_pattern_auth_entries(auth_ctx))
    return _collect_unique_files([auth_files], max_files=max_files)


def _ai_debt_files(
    ctx: HolisticContext,
    *,
    max_files: int | None = None,
) -> list[str]:
    """Files relevant to AI debt/migration dimensions."""
    ai_debt = ctx.ai_debt_signals
    migration = ctx.migration_signals
    debt_files: list[dict] = []
    for rpath in ai_debt.get("file_signals", {}):
        debt_files.append({"file": rpath})
    dep_files = migration.get("deprecated_markers", {}).get("files")
    if isinstance(dep_files, dict):
        for entry in dep_files:
            debt_files.append({"file": entry})
    for entry in migration.get("migration_todos", []):
        debt_files.append({"file": entry.get("file", "")})
    return _collect_unique_files([debt_files], max_files=max_files)


def _join_directory_file(directory: str, filename: str) -> str:
    dir_path = directory.rstrip("/")
    return f"{dir_path}/{filename}" if dir_path != "." else filename


def _directory_profile_files(profile: dict, limit: int) -> list[str]:
    return profile.get("files", [])[:limit]


def _flat_directory_entries(ctx: HolisticContext, structure: dict) -> list[dict]:
    struct_files: list[dict] = []
    for entry in structure.get("flat_dir_issues", []):
        if not isinstance(entry, dict):
            continue
        directory = entry.get("directory", "")
        for filepath in _representative_files_for_directory(ctx, directory):
            struct_files.append({"file": filepath})
    return struct_files


def _root_file_entries(structure: dict) -> list[dict]:
    struct_files: list[dict] = []
    for root_file in structure.get("root_files", []):
        if root_file.get("role") == "peripheral":
            struct_files.append({"file": root_file["file"]})
    return struct_files


def _largest_directory_entries(dir_profiles: dict) -> list[dict]:
    struct_files: list[dict] = []
    largest_dirs = sorted(
        dir_profiles.items(),
        key=lambda item: -item[1].get("file_count", 0),
    )[:3]
    for dir_key, profile in largest_dirs:
        for fname in _directory_profile_files(profile, 3):
            struct_files.append({"file": _join_directory_file(dir_key, fname)})
    return struct_files


def _claim_mutual_coupling_edge(
    edge: str,
    coupling_matrix: dict,
    seen_edges: set[str],
) -> tuple[str, str] | None:
    if " → " not in edge:
        return None
    left, right = edge.split(" → ", 1)
    reverse = f"{right} → {left}"
    if reverse not in coupling_matrix or edge in seen_edges:
        return None
    seen_edges.add(edge)
    seen_edges.add(reverse)
    return left, right


def _coupled_directory_entries(dir_profiles: dict, coupling_matrix: dict) -> list[dict]:
    struct_files: list[dict] = []
    seen_edges: set[str] = set()
    for edge in coupling_matrix:
        pair = _claim_mutual_coupling_edge(edge, coupling_matrix, seen_edges)
        if pair is None:
            continue
        for directory in pair:
            profile = dir_profiles.get(directory, {})
            for fname in _directory_profile_files(profile, 2):
                struct_files.append({"file": _join_directory_file(directory, fname)})
    return struct_files


def _package_org_files(
    ctx: HolisticContext,
    *,
    max_files: int | None = None,
) -> list[str]:
    """Files relevant to package organization dimensions."""
    structure = ctx.structure
    dir_profiles = structure.get("directory_profiles", {})
    struct_files = [
        *_flat_directory_entries(ctx, structure),
        *_root_file_entries(structure),
        *_largest_directory_entries(dir_profiles),
        *_coupled_directory_entries(
            dir_profiles, structure.get("coupling_matrix", {})
        ),
    ]
    return _collect_unique_files([struct_files], max_files=max_files)


def _state_design_files(
    ctx: HolisticContext,
    *,
    max_files: int | None = None,
) -> list[str]:
    """Files relevant to state/design integrity dimensions."""
    evidence = ctx.scan_evidence
    mutable_files = [
        item for item in evidence.get("mutable_globals", []) if isinstance(item, dict)
    ]
    complexity_files = [
        item
        for item in evidence.get("complexity_hotspots", [])[:10]
        if isinstance(item, dict)
    ]
    error_files = [
        item for item in evidence.get("error_hotspots", [])[:10] if isinstance(item, dict)
    ]
    density_files = [
        {"file": item["file"]}
        for item in evidence.get("signal_density", [])[:10]
        if isinstance(item, dict) and item.get("file")
    ]
    return _collect_unique_files(
        [mutable_files, complexity_files, error_files, density_files],
        max_files=max_files,
    )


__all__ = [
    "_ai_debt_files",
    "_authorization_files",
    "_package_org_files",
    "_state_design_files",
]
