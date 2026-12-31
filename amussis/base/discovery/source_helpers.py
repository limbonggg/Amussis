"""Helper routines for source-file discovery in :mod:`amussis.base.discovery.source`.

The discovery entrypoints (``collect_exclude_dirs``, ``_find_source_files_cached``
and ``_git_ignored_relpaths``) stay in ``source`` so that existing monkeypatches
of that module's tool-execution seams and runtime accessors keep taking effect.
This module holds the pure decomposition helpers they delegate to.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from amussis.base.discovery.file_paths import (
    _normalize_exclusion,
    matches_exclusion,
    normalize_path_separators as _normalize_path_separators,
    safe_relpath as _safe_relpath,
)
from amussis.base.discovery.paths import get_project_root, is_within
from amussis.base.process_runner import BoundedCompletedProcess
from amussis.base.runtime_state import RuntimeContext, SourceFileCache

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
        ".svn", ".hg",
        ".hermes",
        ".omh",
    }
)


@dataclass(frozen=True)
class SourceDiscoveryOptions:
    """Options bundle for source-file discovery and cache lookups.

    ``respect_gitignore=None`` inherits the runtime flag (default True,
    wired from the ``respect_gitignore`` project config key at CLI
    startup); an explicit False disables gitignore filtering for this
    call so ignored files are discovered again.
    """

    exclusions: tuple[str, ...] | None = None
    extra_exclusions: tuple[str, ...] = ()
    project_root: Path | None = None
    source_file_cache: SourceFileCache | None = None
    respect_gitignore: bool | None = None


@dataclass(frozen=True)
class DiscoveryTarget:
    """Resolved inputs for one source-file discovery walk."""

    root: Path
    project_root: Path
    extensions: tuple[str, ...]
    respect_gitignore: bool
    cache: SourceFileCache | None
    scoped_files: frozenset[str] | None
    all_exclusions: tuple[str, ...]
    cache_key: tuple[object, ...]


def _is_default_excluded_name(name: str) -> bool:
    return name in DEFAULT_EXCLUSIONS or name.endswith(".egg-info")


def _is_virtualenv_name(name: str) -> bool:
    return name.startswith(".venv") or name.startswith("venv")


def _matches_extra_dir_exclusion(
    name: str, rel_path: str, extra: tuple[str, ...]
) -> bool:
    direct_forms = (name, f"{name}/**", f"{name}/*")
    return any(
        matches_exclusion(rel_path, exclusion) or exclusion in direct_forms
        for exclusion in extra
    )


def _is_excluded_dir(name: str, rel_path: str, extra: tuple[str, ...]) -> bool:
    return (
        _is_default_excluded_name(name)
        or _is_virtualenv_name(name)
        or _matches_extra_dir_exclusion(name, rel_path, extra)
    )


def _project_relative_absolute_exclusion(
    raw: str, project_root: Path
) -> str | None:
    if not Path(raw).is_absolute():
        return None
    try:
        resolved = Path(raw).resolve()
        resolved.relative_to(project_root.resolve())
    except (OSError, ValueError):
        return None
    return str(resolved)


def resolve_exclude_dir_paths(
    patterns: set[str],
    *,
    project_root: Path,
    scan_root: Path,
) -> list[str]:
    """Resolve plain exclusion patterns to absolute directory paths."""
    root = scan_root if scan_root.is_absolute() else project_root / scan_root
    external: set[str] = set()
    for raw in patterns:
        pattern = _normalize_exclusion(raw)
        if not pattern or "*" in pattern:
            continue
        resolved = _project_relative_absolute_exclusion(raw, project_root)
        if resolved is not None:
            external.add(resolved)
        elif "/" in pattern:
            external.add(str(project_root / pattern))
        else:
            external.add(str(root / pattern))
    return sorted(external)


def _resolve_project_root(
    options: SourceDiscoveryOptions, runtime: RuntimeContext
) -> Path:
    if options.project_root is not None:
        return options.project_root.resolve()
    return get_project_root(runtime=runtime)


def _resolve_effective_gitignore(
    options: SourceDiscoveryOptions, runtime: RuntimeContext
) -> bool:
    if options.respect_gitignore is not None:
        return options.respect_gitignore
    return runtime.respect_gitignore


def _resolve_source_cache(
    options: SourceDiscoveryOptions, runtime: RuntimeContext
) -> SourceFileCache | None:
    cache = options.source_file_cache
    if cache is None and runtime.cache_enabled:
        return runtime.source_file_cache
    return cache


def resolve_discovery_target(
    path: str,
    extensions: tuple[str, ...],
    options: SourceDiscoveryOptions,
    runtime: RuntimeContext,
) -> DiscoveryTarget:
    """Resolve root, caches, exclusions and the cache key for one lookup."""
    project_root = _resolve_project_root(options, runtime)
    root = Path(path)
    if not root.is_absolute():
        root = project_root / root
    respect_gitignore = _resolve_effective_gitignore(options, runtime)
    cache = _resolve_source_cache(options, runtime)
    scoped_files = runtime.scoped_files
    cache_key = (
        str(root),
        extensions,
        options.exclusions,
        options.extra_exclusions,
        str(project_root),
        respect_gitignore,
        scoped_files,
    )
    all_exclusions = (options.exclusions or ()) + options.extra_exclusions
    return DiscoveryTarget(
        root=root,
        project_root=project_root,
        extensions=extensions,
        respect_gitignore=respect_gitignore,
        cache=cache,
        scoped_files=scoped_files,
        all_exclusions=all_exclusions,
        cache_key=cache_key,
    )


def split_ignored_dirs(
    ignored_relpaths: frozenset[str] | None,
) -> tuple[tuple[str, ...], frozenset[str]]:
    """Split collapsed ``dir/`` gitignore entries into prefixes and names."""
    prefixes = (
        tuple(p for p in ignored_relpaths if p.endswith("/"))
        if ignored_relpaths
        else ()
    )
    return prefixes, frozenset(prefix.removesuffix("/") for prefix in prefixes)


def _is_ignored_scan_dir(
    dirname: str, rel_scan_dir: str, ignored_dirs: frozenset[str]
) -> bool:
    if not ignored_dirs:
        return False
    rel_child = dirname if rel_scan_dir == "." else f"{rel_scan_dir}/{dirname}"
    return rel_child in ignored_dirs


def _kept_subdirs(
    dirpath: str,
    dirnames: list[str],
    rel_dir: str,
    rel_scan_dir: str,
    all_exclusions: tuple[str, ...],
    ignored_dirs: frozenset[str],
    is_excluded_dir: Callable[[str, str, tuple[str, ...]], bool],
) -> list[str]:
    kept: list[str] = []
    for dirname in dirnames:
        if is_excluded_dir(dirname, rel_dir + "/" + dirname, all_exclusions):
            continue
        if _is_ignored_scan_dir(dirname, rel_scan_dir, ignored_dirs):
            continue
        if os.path.exists(os.path.join(dirpath, dirname, ".git")):
            continue
        kept.append(dirname)
    return kept


def _is_gitignored_file(
    full: str,
    root: Path,
    ignored_relpaths: frozenset[str] | None,
    ignored_dir_prefixes: tuple[str, ...],
) -> bool:
    if ignored_relpaths is None:
        return False
    rel_scan = _normalize_path_separators(os.path.relpath(full, str(root)))
    return rel_scan in ignored_relpaths or any(
        rel_scan.startswith(prefix) for prefix in ignored_dir_prefixes
    )


def _matches_any_exclusion(
    rel_file: str, all_exclusions: tuple[str, ...]
) -> bool:
    return bool(all_exclusions) and any(
        matches_exclusion(rel_file, ex) for ex in all_exclusions
    )


def _symlink_escapes_scan_root(full: str, scan_root: Path) -> bool:
    return os.path.islink(full) and not is_within(
        Path(os.path.realpath(full)), scan_root
    )


def _directory_escapes_scan_root(dirpath: str, scan_root: Path) -> bool:
    """True when a walked directory's real location leaves *scan_root*.

    ``os.walk`` follows its own root, so a root reached through a symlinked
    parent would otherwise be indistinguishable from a real one: this check
    resolves each walked directory once and re-bounds the walk there.
    """
    return not is_within(Path(os.path.realpath(dirpath)), scan_root)


def _include_walked_file(
    full: str,
    rel_file: str,
    target: DiscoveryTarget,
    resolved_scan_root: Path,
    ignored_relpaths: frozenset[str] | None,
    ignored_dir_prefixes: tuple[str, ...],
) -> bool:
    if _is_gitignored_file(
        full, target.root, ignored_relpaths, ignored_dir_prefixes
    ):
        return False
    if _matches_any_exclusion(rel_file, target.all_exclusions):
        return False
    if _symlink_escapes_scan_root(full, resolved_scan_root):
        return False
    return True


def walk_source_files(
    target: DiscoveryTarget,
    ignored_relpaths: frozenset[str] | None,
    ignored_dir_prefixes: tuple[str, ...],
    ignored_dirs: frozenset[str],
    *,
    is_excluded_dir: Callable[[str, str, tuple[str, ...]], bool],
) -> list[str]:
    """Walk *target.root* collecting matching project-relative files."""
    resolved_scan_root = Path(os.path.realpath(str(target.root)))
    files: list[str] = []
    for dirpath, dirnames, filenames in os.walk(target.root):
        if _directory_escapes_scan_root(dirpath, resolved_scan_root):
            continue
        rel_dir = _normalize_path_separators(
            _safe_relpath(dirpath, target.project_root)
        )
        rel_scan_dir = (
            _normalize_path_separators(os.path.relpath(dirpath, str(target.root)))
            if ignored_dirs
            else ""
        )
        dirnames[:] = sorted(
            _kept_subdirs(
                dirpath,
                dirnames,
                rel_dir,
                rel_scan_dir,
                target.all_exclusions,
                ignored_dirs,
                is_excluded_dir,
            )
        )
        for fname in filenames:
            if not fname.endswith(target.extensions):
                continue
            full = os.path.join(dirpath, fname)
            rel_file = _normalize_path_separators(
                _safe_relpath(full, target.project_root)
            )
            if not _include_walked_file(
                full,
                rel_file,
                target,
                resolved_scan_root,
                ignored_relpaths,
                ignored_dir_prefixes,
            ):
                continue
            files.append(rel_file)
    return files


def git_failure_reason(result: BoundedCompletedProcess[bytes]) -> str:
    detail = result.stderr.decode("utf-8", errors="surrogateescape").strip()
    first_line = detail.splitlines()[0].strip() if detail else ""
    reason = f"git ls-files exited {result.returncode}"
    if first_line:
        reason += f": {first_line[:200]}"
    return reason


def decode_git_entries(stdout: bytes) -> frozenset[str]:
    entries = stdout.decode("utf-8", errors="surrogateescape").split("\0")
    return frozenset(
        normalized
        for entry in entries
        if entry
        and (normalized := _normalize_path_separators(entry).removeprefix("./"))
    )
