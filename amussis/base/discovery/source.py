"""Source-file discovery, exclusions, and scan-scoped content caching."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from amussis.base.discovery.file_paths import matches_exclusion
from amussis.base.discovery.file_paths import (
    _normalize_exclusion,
)
from amussis.base.discovery.file_paths import (
    normalize_path_separators as _normalize_path_separators,
)
from amussis.base.discovery.file_paths import (
    safe_relpath as _safe_relpath,
)
from amussis.base.discovery.paths import get_project_root
from amussis.base.runtime_state import (
    FileTextReadResult,
    RuntimeContext,
    SourceFileCache,
    resolve_runtime_context,
)

# Directories that are never useful to scan — always pruned during traversal.
DEFAULT_EXCLUSIONS = frozenset(
    {
        "node_modules",
        ".git",
        "__pycache__",
        ".venv",
        ".venv*",
        "venv",
        ".env",
        "dist",
        "build",
        ".next",
        ".nuxt",
        ".output",
        ".tox",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".eggs",
        "*.egg-info",
        ".svn",
        ".hg",
        # Agent/runtime trees that can live inside a scanned project but are
        # never part of it: scanning them would attribute thousands of foreign
        # files to the repository under review.
        ".hermes",
        ".omh",
    }
)


@dataclass(frozen=True)
class SourceDiscoveryOptions:
    """Options bundle for source-file discovery and cache lookups."""

    exclusions: tuple[str, ...] | None = None
    extra_exclusions: tuple[str, ...] = ()
    project_root: Path | None = None
    source_file_cache: SourceFileCache | None = None


def set_exclusions(
    patterns: list[str],
    *,
    runtime: RuntimeContext | None = None,
) -> None:
    """Set global exclusion patterns (called once from CLI at startup)."""
    resolved_runtime = resolve_runtime_context(runtime)
    resolved_runtime.exclusions = tuple(patterns)
    resolved_runtime.source_file_cache.clear()


def get_exclusions(*, runtime: RuntimeContext | None = None) -> tuple[str, ...]:
    """Return current extra exclusion patterns."""
    return resolve_runtime_context(runtime).exclusions


def enable_file_cache(*, runtime: RuntimeContext | None = None) -> None:
    """Start a scan-scoped cache pass.

    Enabling marks the beginning of a fresh pass over the tree, so file lists
    discovered by an earlier pass are no longer trustworthy: files may have
    been added or removed since. Both caches are emptied before
    ``cache_enabled`` is raised, so a reader that observes the flag can never
    be served data from the previous pass.

    The clear is unconditional rather than tied to a disabled->enabled
    transition. Callers that care about nesting already guard with
    ``is_file_cache_enabled()`` (``file_cache_scope`` and the review builders),
    while a caller that opens a pass without a matching ``disable`` -- e.g. a
    scan whose ``enable_parse_cache()`` raised before its ``try`` block began --
    leaves the flag raised. Treating every ``enable`` as a fresh pass means such
    a leak costs one dict clear instead of resurrecting the stale file list on
    the next scan.
    """
    resolved_runtime = resolve_runtime_context(runtime)
    resolved_runtime.source_file_cache.clear()
    resolved_runtime.file_text_cache.enable()
    resolved_runtime.cache_enabled = True


def disable_file_cache(*, runtime: RuntimeContext | None = None) -> None:
    """End the scan-scoped cache pass and free cached state."""
    resolved_runtime = resolve_runtime_context(runtime)
    # Lower the flag first: once it is False discovery stops consulting the
    # cache, so clearing afterwards cannot race a reader into stale data.
    resolved_runtime.cache_enabled = False
    resolved_runtime.file_text_cache.disable()
    resolved_runtime.source_file_cache.clear()


@contextmanager
def file_cache_scope(*, runtime: RuntimeContext | None = None) -> Iterator[None]:
    """Temporarily enable file cache within a context, with nested safety."""
    resolved_runtime = resolve_runtime_context(runtime)
    was_enabled = resolved_runtime.cache_enabled
    if not was_enabled:
        enable_file_cache(runtime=resolved_runtime)
    try:
        yield
    finally:
        if not was_enabled:
            disable_file_cache(runtime=resolved_runtime)


def is_file_cache_enabled(*, runtime: RuntimeContext | None = None) -> bool:
    """Return whether scan-scoped file cache is currently enabled."""
    return resolve_runtime_context(runtime).cache_enabled


def read_file_text(filepath: str, *, runtime: RuntimeContext | None = None) -> str | None:
    """Read a file as text, with optional caching.

    Discovery keys are relative to the project root of the resolved runtime,
    which is not the process CWD when a scan targets another tree
    (``--state``-inferred root, ``AMUSSIS_ROOT``, a subdirectory scan);
    they are anchored there before reading.
    """
    resolved = resolve_runtime_context(runtime)
    return resolved.file_text_cache.read(
        filepath, project_root=get_project_root(runtime=resolved)
    )


def read_file_text_result(
    filepath: str,
    *,
    runtime: RuntimeContext | None = None,
) -> FileTextReadResult:
    """Read a file as text and include read-status metadata."""
    resolved = resolve_runtime_context(runtime)
    return resolved.file_text_cache.read_result(
        filepath, project_root=get_project_root(runtime=resolved)
    )


def clear_source_file_cache_for_tests(*, runtime: RuntimeContext | None = None) -> None:
    resolve_runtime_context(runtime).source_file_cache.clear()


def collect_exclude_dirs(
    scan_root: Path,
    *,
    extra_exclusions: tuple[str, ...] | None = None,
    runtime: RuntimeContext | None = None,
) -> list[str]:
    """All exclusion directories as absolute paths, for passing to external tools.

    Combines DEFAULT_EXCLUSIONS (non-glob entries) + get_exclusions() (runtime/config),
    resolves each against *scan_root*. Filters out glob patterns (``*`` in name)
    since most CLI tools want plain directory paths.

    A relative *scan_root* is resolved against the project root first: external
    tools (e.g. bandit) are handed absolute scan targets, so relative exclude
    paths would never match and the excludes would be silently ignored.
    """
    resolved_exclusions = (
        extra_exclusions
        if extra_exclusions is not None
        else get_exclusions(runtime=runtime)
    )
    project_root = get_project_root(runtime=runtime)
    root = scan_root if scan_root.is_absolute() else project_root / scan_root
    patterns = set()
    for pat in DEFAULT_EXCLUSIONS:
        if "*" not in pat:
            patterns.add(pat)
    patterns.update(p for p in resolved_exclusions if p and "*" not in p)
    # Normalise exactly the way ``matches_exclusion`` does, then anchor each
    # pattern where that grammar says it points. A leading "/" or a
    # project-absolute path must name the same directory here as it does
    # internally, instead of being forwarded as a filesystem path the external
    # tool honours and discovery ignores.
    external: set[str] = set()
    for raw in patterns:
        pattern = _normalize_exclusion(raw)
        if not pattern or "*" in pattern:
            continue
        if Path(raw).is_absolute():
            # A real absolute target (``amussis exclude /abs/path``) is what
            # the caller asked the external tool to skip. Re-anchoring it and
            # joining it onto a subdirectory scan root would double-prefix it
            # (``<root>/src/src/legacy``) and the tool would ignore it.
            try:
                resolved = Path(raw).resolve()
                resolved.relative_to(project_root.resolve())
            except (OSError, ValueError):
                resolved = None
            if resolved is not None:
                external.add(str(resolved))
                continue
        if "/" in pattern:
            # A pattern with a separator is project-root relative in
            # ``matches_exclusion``; joining it onto the scan root would prefix
            # the scan root twice when the scan targets a subdirectory.
            external.add(str(project_root / pattern))
        else:
            # A bare name matches at any depth internally; the concrete
            # directory handed to the external tool is the one under its scan
            # target.
            external.add(str(root / pattern))
    return sorted(external)


def _is_excluded_dir(name: str, rel_path: str, extra: tuple[str, ...]) -> bool:
    in_default_exclusions = name in DEFAULT_EXCLUSIONS or name.endswith(".egg-info")
    is_virtualenv_dir = name.startswith(".venv") or name.startswith("venv")
    matches_extra_exclusion = bool(
        extra
        and any(
            matches_exclusion(rel_path, exclusion)
            or exclusion == name
            or exclusion == name + "/**"
            or exclusion == name + "/*"
            for exclusion in extra
        )
    )
    return in_default_exclusions or is_virtualenv_dir or matches_extra_exclusion


def _find_source_files_cached(
    path: str,
    extensions: tuple[str, ...],
    options: SourceDiscoveryOptions | None = None,
    *,
    runtime: RuntimeContext | None = None,
) -> tuple[str, ...]:
    """File discovery using os.walk with traversal-time pruning, cache-aware.

    The runtime cache is consulted only while a scan pass has caching enabled
    (``enable_file_cache`` / ``file_cache_scope``). Outside a pass every call
    walks the tree, so an embedded caller that rescans after the tree changed
    can never be served a list from the previous pass. A caller that injects
    its own ``source_file_cache`` owns invalidating it.
    """
    resolved_runtime = resolve_runtime_context(runtime)
    resolved_options = options or SourceDiscoveryOptions()
    resolved_project_root = (
        resolved_options.project_root.resolve()
        if resolved_options.project_root is not None
        else get_project_root(runtime=resolved_runtime)
    )
    root = Path(path)
    if not root.is_absolute():
        root = resolved_project_root / root
    # Only trust the ambient cache inside an explicit scan pass. The key holds
    # the absolute scan root as well as the project root because results are
    # relative to the latter: two scans of different roots in one process must
    # never share an entry.
    cache = resolved_options.source_file_cache
    if cache is None and resolved_runtime.cache_enabled:
        cache = resolved_runtime.source_file_cache
    cache_key = (
        str(root),
        extensions,
        resolved_options.exclusions,
        resolved_options.extra_exclusions,
        str(resolved_project_root),
    )
    if cache is not None:
        cached = cache.get(cache_key)
        if cached is not None:
            return cached

    all_exclusions = (
        (resolved_options.exclusions or ()) + resolved_options.extra_exclusions
    )
    ext_set = set(extensions)
    files: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = _normalize_path_separators(
            _safe_relpath(dirpath, resolved_project_root)
        )
        dirnames[:] = sorted(
            d
            for d in dirnames
            if not _is_excluded_dir(d, rel_dir + "/" + d, all_exclusions)
            and not os.path.exists(os.path.join(dirpath, d, ".git"))
        )
        for fname in filenames:
            if any(fname.endswith(ext) for ext in ext_set):
                full = os.path.join(dirpath, fname)
                rel_file = _normalize_path_separators(
                    _safe_relpath(full, resolved_project_root)
                )
                if all_exclusions and any(
                    matches_exclusion(rel_file, ex) for ex in all_exclusions
                ):
                    continue
                files.append(rel_file)
    result = tuple(sorted(files))
    if cache is not None:
        cache.put(cache_key, result)
    return result


def find_source_files(
    path: str | Path,
    extensions: list[str],
    options: SourceDiscoveryOptions | None = None,
    *,
    runtime: RuntimeContext | None = None,
) -> list[str]:
    """Find all files with given extensions under a path, excluding patterns."""
    resolved_runtime = resolve_runtime_context(runtime)
    resolved_options = options or SourceDiscoveryOptions()
    resolved_project_root = get_project_root(
        project_root=resolved_options.project_root,
        runtime=resolved_runtime,
    )
    resolved_extra_exclusions = (
        resolved_options.extra_exclusions
        if resolved_options.extra_exclusions
        else get_exclusions(runtime=resolved_runtime)
    )
    return list(
        _find_source_files_cached(
            str(path),
            tuple(extensions),
            SourceDiscoveryOptions(
                exclusions=resolved_options.exclusions,
                extra_exclusions=resolved_extra_exclusions,
                project_root=resolved_project_root,
                source_file_cache=resolved_options.source_file_cache,
            ),
            runtime=resolved_runtime,
        )
    )


def find_ts_files(path: str | Path, *, runtime: RuntimeContext | None = None) -> list[str]:
    """Find TypeScript ``.ts`` source files (excluding ``.tsx``)."""
    if runtime is None:
        return find_source_files(path, [".ts"])
    return find_source_files(path, [".ts"], runtime=runtime)


def find_ts_and_tsx_files(
    path: str | Path,
    *,
    runtime: RuntimeContext | None = None,
) -> list[str]:
    """Find TypeScript source files across ``.ts`` and ``.tsx`` extensions."""
    if runtime is None:
        return find_source_files(path, [".ts", ".tsx"])
    return find_source_files(path, [".ts", ".tsx"], runtime=runtime)


def find_tsx_files(path: str | Path, *, runtime: RuntimeContext | None = None) -> list[str]:
    if runtime is None:
        return find_source_files(path, [".tsx"])
    return find_source_files(path, [".tsx"], runtime=runtime)


def find_sql_files(path: str | Path, *, runtime: RuntimeContext | None = None) -> list[str]:
    """Find ``.sql`` source files (migrations, schema dumps, seed scripts).

    No language plugin lists ``.sql`` in its ``extensions``, so this is the only
    way to reach SQL text through the discovery layer: a check gated on the
    extension is unreachable from any ``file_finder`` feed. The TypeScript
    plugin's RLS-bypass check uses it for exactly that reason.
    """
    if runtime is None:
        return find_source_files(path, [".sql"])
    return find_source_files(path, [".sql"], runtime=runtime)


def find_js_and_jsx_files(
    path: str | Path,
    *,
    runtime: RuntimeContext | None = None,
) -> list[str]:
    """Find JavaScript source files across common extensions."""
    exts = [".js", ".jsx", ".mjs", ".cjs"]
    if runtime is None:
        return find_source_files(path, exts)
    return find_source_files(path, exts, runtime=runtime)


def find_js_ts_and_tsx_files(
    path: str | Path,
    *,
    runtime: RuntimeContext | None = None,
) -> list[str]:
    """Find JavaScript + TypeScript source files across common extensions."""
    exts = [".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"]
    if runtime is None:
        return find_source_files(path, exts)
    return find_source_files(path, exts, runtime=runtime)


def find_py_files(path: str | Path, *, runtime: RuntimeContext | None = None) -> list[str]:
    if runtime is None:
        return find_source_files(path, [".py"])
    return find_source_files(path, [".py"], runtime=runtime)


__all__ = [
    "DEFAULT_EXCLUSIONS",
    "SourceDiscoveryOptions",
    "collect_exclude_dirs",
    "set_exclusions",
    "get_exclusions",
    "enable_file_cache",
    "disable_file_cache",
    "file_cache_scope",
    "is_file_cache_enabled",
    "read_file_text",
    "read_file_text_result",
    "clear_source_file_cache_for_tests",
    "find_source_files",
    "find_ts_files",
    "find_ts_and_tsx_files",
    "find_tsx_files",
    "find_sql_files",
    "find_js_and_jsx_files",
    "find_js_ts_and_tsx_files",
    "find_py_files",
]
