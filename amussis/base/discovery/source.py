"""Source-file discovery, exclusions, and scan-scoped content caching.

Gitignore filtering (default on): when the scan root is inside a git
worktree, discovery excludes exactly the paths git itself reports as
untracked-and-ignored for that root. Tracked files are never reported
that way, so committed code matching a pattern is always scanned, and
untracked non-ignored files are scanned as well. Outside a worktree
there is no filtering. See :func:`_git_ignored_relpaths`.

Scope boundary: this filtering covers amussis's own enumeration -- the
``os.walk`` in :func:`_find_source_files_cached` behind ``find_source_files``
/ ``find_py_files`` / ``find_ts_and_tsx_files`` and the language finders that
delegate to them, plus external tools handed that discovered file list
(e.g. bandit's discovered-targets mode) -- and tools that re-enumerate
the tree themselves but are handed the computed set:
:func:`get_gitignore_exclude_relpaths` /
:func:`collect_gitignore_exclude_paths` expose the scan-root-keyed
classification over ``gitignore_cache``, so adapters never re-run git
per tool. Ruff receives the ignored paths as ``--exclude`` entries
(its ``--no-respect-gitignore`` stays, so amussis's classification --
tracked files never excluded -- is the only one in effect), and jscpd
receives them as ``--ignore`` globs with ``--no-gitignore`` for the
same reason. When no set is available (non-git tree,
``respect_gitignore`` off, git failure) adapters receive nothing and
tools behave exactly as they did before threading existed;
``respect_gitignore`` claims no more than that.

If git cannot classify the tree (dubious ownership, timeout, missing
binary), filtering degrades to an unfiltered scan and logs a WARNING
so the reduced coverage is visible instead of silent.
"""

from __future__ import annotations

import logging
import os
import subprocess  # nosec B404
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from amussis.base.exec_resolution import (
    UnsafeToolInvocationError,
    build_child_env,
    prepare_spawn_command,
    resolve_tool_path,
)
from amussis.base.git_context import read_only_git_argv
from amussis.base.process_runner import (
    LARGE_MAX_OUTPUT_BYTES,
    BoundedCompletedProcess,
    run_bounded,
)
from amussis.base.discovery.git_ancestor import _has_git_ancestor
from amussis.base.discovery.paths import get_project_root
from amussis.base.discovery.source_helpers import (
    DEFAULT_EXCLUSIONS,
    SourceDiscoveryOptions,
    _is_excluded_dir as _is_excluded_dir_impl,
    decode_git_entries,
    git_failure_reason,
    resolve_discovery_target,
    resolve_exclude_dir_paths,
    split_ignored_dirs,
    walk_source_files,
)
from amussis.base.runtime_state import (
    FileTextReadResult,
    RuntimeContext,
    gitignore_cache_key,
    resolve_runtime_context,
)
from amussis.base.text_utils import clear_text_caches

logger = logging.getLogger(__name__)

_GITIGNORE_TIMEOUT_SECONDS = 15


def set_exclusions(
    patterns: list[str],
    *,
    runtime: RuntimeContext | None = None,
) -> None:
    """Set global exclusion patterns (called once from CLI at startup)."""
    resolved_runtime = resolve_runtime_context(runtime)
    resolved_runtime.exclusions = tuple(patterns)
    resolved_runtime.source_file_cache.clear()
    resolved_runtime.clear_gitignore_cache()


def get_exclusions(*, runtime: RuntimeContext | None = None) -> tuple[str, ...]:
    """Return current extra exclusion patterns."""
    return resolve_runtime_context(runtime).exclusions


def set_respect_gitignore(
    value: bool,
    *,
    runtime: RuntimeContext | None = None,
) -> None:
    """Set whether discovery excludes gitignored files (CLI startup)."""
    resolved_runtime = resolve_runtime_context(runtime)
    resolved_runtime.respect_gitignore = bool(value)
    resolved_runtime.source_file_cache.clear()
    resolved_runtime.clear_gitignore_cache()


def get_respect_gitignore(*, runtime: RuntimeContext | None = None) -> bool:
    """Return whether discovery currently excludes gitignored files."""
    return resolve_runtime_context(runtime).respect_gitignore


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
    resolved_runtime.clear_gitignore_cache()
    resolved_runtime.file_text_cache.enable()
    clear_text_caches()
    resolved_runtime.cache_enabled = True


def disable_file_cache(*, runtime: RuntimeContext | None = None) -> None:
    """End the scan-scoped cache pass and free cached state."""
    resolved_runtime = resolve_runtime_context(runtime)
    resolved_runtime.cache_enabled = False
    resolved_runtime.file_text_cache.disable()
    resolved_runtime.source_file_cache.clear()
    resolved_runtime.clear_gitignore_cache()
    clear_text_caches()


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
    resolved = resolve_runtime_context(runtime)
    resolved.source_file_cache.clear()
    resolved.clear_gitignore_cache()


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
    patterns = {pat for pat in DEFAULT_EXCLUSIONS if "*" not in pat}
    patterns.update(p for p in resolved_exclusions if p and "*" not in p)
    return resolve_exclude_dir_paths(
        patterns,
        project_root=get_project_root(runtime=runtime),
        scan_root=scan_root,
    )


def _is_excluded_dir(name: str, rel_path: str, extra: tuple[str, ...]) -> bool:
    return _is_excluded_dir_impl(name, rel_path, extra)


def _warn_gitignore_unavailable(root: Path, reason: str) -> None:
    """Make a degraded (unfiltered) gitignore classification visible.

    ``logger.warning`` is the package's degradation channel: the
    configured handler writes WARNING and above to stderr at the
    default level (see ``amussis.base.output.logging_setup``), so a
    dubious-ownership or timeout failure reaches the user instead of
    silently scanning a tree git could not classify.
    """
    logger.warning(
        "gitignore filtering unavailable for %s (%s); scanning unfiltered",
        root,
        reason,
    )


def _git_ignored_relpaths(root: Path) -> frozenset[str] | None:
    """Ignored paths under *root* relative to *root*, per git itself.

    Runs one ``git ls-files --others --ignored --exclude-standard
    --directory -z`` with *root* as cwd. That listing is exactly the
    untracked-but-ignored set under *root*: nested/per-directory
    ``.gitignore`` files, negations, ``.git/info/exclude`` and the global
    excludes file are all applied by git, and tracked files are excluded
    by construction (``--others``), so a force-tracked file matching a
    pattern is never reported. ``check-ignore`` is deliberately not used:
    it would need every candidate path fed to it, and the ``--others``
    listing is untracked-only by construction, independent of how a
    given git version classifies tracked pathnames there.

    ``--directory`` collapses a directory git classifies as wholly
    untracked-and-ignored into a single ``dir/`` entry; the walk prunes
    exactly those prefixes so it never descends a ``target/``-style tree
    just to filter its files one by one. Empirically (git 2.56, verified
    against nested, negated and partially tracked fixtures) git never
    collapses a directory containing any tracked or non-ignored
    untracked file -- it recurses and lists the ignored entries
    individually -- so a collapsed prefix can never cover a tracked
    file. Prefixes must only ever come from this listing: deriving one
    from an ignored file's ancestors (``target/a.py`` -> ``target/``)
    would swallow tracked siblings under the same directory.

    Returns None -- meaning no filtering -- when *root* is not a
    directory or is not inside a git worktree (the normal unfiltered
    case, deliberately silent), and likewise when git is unavailable or
    fails (dubious ownership, bare repository spelling, timeout): a
    tree git cannot classify is scanned exactly as before, but that
    degradation logs a WARNING via :func:`_warn_gitignore_unavailable`
    instead of passing silently. Callers must not distinguish None from
    an empty set semantically; None only records that git did not
    classify the tree.

    Interaction notes:

    * Subdirectory scan roots: git runs with cwd=*root*, so its listing
      is limited to that subtree and relative to it, while patterns from
      the worktree root and intermediate ``.gitignore`` files still
      apply -- git's own subdir semantics.
    * Nested repositories/submodules: git discovers the nearest worktree
      above *root*, so scanning a nested repo root applies that repo's
      rules. Scanning a parent does not descend into a nested repo here
      (git lists it as one untracked entry, never its files); the walk's
      pre-existing prune of any directory containing ``.git`` applies
      the same boundary.
    * Symlinked roots: the guard resolves *root* before looking for a
      worktree (including an external link to a repo subdirectory), git
      canonicalises its cwd, and walked files are matched by their
      suffix relative to the walked root spelling, so an alias root
      resolves to the same suffixes git reports.
    """
    if not root.is_dir() or not _has_git_ancestor(root):
        return None
    git_path = resolve_tool_path("git", root)
    if not git_path:
        _warn_gitignore_unavailable(root, "git executable not found")
        return None
    result = _run_git_ignored_listing(root, git_path)
    if result is None:
        return None
    if getattr(result, "truncated", False):
        _warn_gitignore_unavailable(
            root, "git ls-files output exceeded the size cap"
        )
        return None
    if result.returncode != 0:
        _warn_gitignore_unavailable(root, git_failure_reason(result))
        return None
    return decode_git_entries(result.stdout)


def _run_git_ignored_listing(
    root: Path, git_path: str
) -> BoundedCompletedProcess[bytes] | None:
    """Run the bounded ``git ls-files`` listing, warning on spawn failures."""
    try:
        return run_bounded(
            prepare_spawn_command(
                read_only_git_argv(
                    git_path,
                    "-C",
                    str(root),
                    "ls-files",
                    "--others",
                    "--ignored",
                    "--directory",
                    "--exclude-standard",
                    "-z",
                )
            ),
            capture_output=True,
            text=False,
            timeout=_GITIGNORE_TIMEOUT_SECONDS,
            max_output_bytes=LARGE_MAX_OUTPUT_BYTES,
            env=build_child_env(),
            scan_root=root,
        )
    except subprocess.TimeoutExpired:
        reason = f"git ls-files timed out after {_GITIGNORE_TIMEOUT_SECONDS} seconds"
        _warn_gitignore_unavailable(root, reason)
        return None
    except (OSError, UnsafeToolInvocationError) as exc:
        _warn_gitignore_unavailable(root, str(exc))
        return None


def _ignored_relpaths_for_root(
    root: Path,
    *,
    runtime: RuntimeContext,
    respect_gitignore: bool,
) -> frozenset[str] | None:
    """Gitignored set for *root*, memoised for the duration of a scan pass.

    Inside a pass (``cache_enabled``) the memo makes this one git
    subprocess per scan root, however many finders query it; the memo is
    cleared on the pass boundaries alongside the source-file cache.
    Outside a pass nothing is memoised, so an embedded caller always
    re-classifies the current tree.
    """
    if not respect_gitignore:
        return None
    if not runtime.cache_enabled:
        return _git_ignored_relpaths(root)
    key = gitignore_cache_key(root)
    with runtime.gitignore_cache_lock:
        if key not in runtime.gitignore_cache:
            runtime.gitignore_cache[key] = _git_ignored_relpaths(root)
        return runtime.gitignore_cache[key]


def _resolve_scan_root(scan_root: Path, *, runtime: RuntimeContext) -> Path:
    return (
        scan_root
        if scan_root.is_absolute()
        else get_project_root(runtime=runtime) / scan_root
    )


def get_gitignore_exclude_relpaths(
    scan_root: Path,
    *,
    runtime: RuntimeContext | None = None,
) -> frozenset[str] | None:
    """Gitignored relpaths under *scan_root* for external-tool excludes.

    The exposure seam for tools that re-enumerate the tree themselves
    (ruff, jscpd): the same scan-root-keyed, memoised classification
    discovery uses (see :func:`_ignored_relpaths_for_root`), so adapters
    never re-run git per tool. Returns ``None`` -- thread nothing --
    when ``respect_gitignore`` is off or git did not classify the tree
    (non-git root, git failure): adapters then behave exactly as they
    did before threading existed. Entries are relative to *scan_root*;
    a wholly ignored directory appears once, with a trailing ``/``.
    """
    resolved_runtime = resolve_runtime_context(runtime)
    return _ignored_relpaths_for_root(
        _resolve_scan_root(scan_root, runtime=resolved_runtime),
        runtime=resolved_runtime,
        respect_gitignore=resolved_runtime.respect_gitignore,
    )


def collect_gitignore_exclude_paths(
    scan_root: Path,
    *,
    runtime: RuntimeContext | None = None,
) -> list[str]:
    """Absolute paths of gitignored entries under *scan_root*, for tool excludes.

    Companion to :func:`get_gitignore_exclude_relpaths` for adapters whose
    exclude flags take filesystem paths (ruff ``--exclude``): each relative
    entry anchored at the resolved scan root, sorted. Empty when no
    classified set is available.
    """
    relpaths = get_gitignore_exclude_relpaths(scan_root, runtime=runtime)
    if not relpaths:
        return []
    resolved_runtime = resolve_runtime_context(runtime)
    resolved_root = _resolve_scan_root(scan_root, runtime=resolved_runtime).resolve()
    # Posix-normalised on every platform: consumers pass these as glob/CLI
    # arguments (ruff --exclude), where backslashes are escape characters,
    # not separators — the native Windows form would never match. rstrip so
    # a filesystem-root scan root does not double the join slash.
    root_posix = resolved_root.as_posix().rstrip("/")
    return sorted(
        f"{root_posix}/{relpath.removesuffix('/')}" for relpath in relpaths
    )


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
    target = resolve_discovery_target(
        path, extensions, options or SourceDiscoveryOptions(), resolved_runtime
    )
    if target.cache is not None:
        cached = target.cache.get(target.cache_key)
        if cached is not None:
            return cached
    ignored_relpaths = _ignored_relpaths_for_root(
        target.root,
        runtime=resolved_runtime,
        respect_gitignore=target.respect_gitignore,
    )
    # Collapsed ``dir/`` entries for O(1) pruning; only prefixes git itself
    # emitted belong here (see ``_git_ignored_relpaths``).
    ignored_dir_prefixes, ignored_dirs = split_ignored_dirs(ignored_relpaths)
    files = walk_source_files(
        target,
        ignored_relpaths,
        ignored_dir_prefixes,
        ignored_dirs,
        is_excluded_dir=_is_excluded_dir,
    )
    if target.scoped_files is not None:
        files = [f for f in files if f in target.scoped_files]
    result = tuple(sorted(files))
    if target.cache is not None:
        target.cache.put(target.cache_key, result)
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
                respect_gitignore=resolved_options.respect_gitignore,
            ),
            runtime=resolved_runtime,
        )
    )


def find_ts_and_tsx_files(
    path: str | Path,
    *,
    runtime: RuntimeContext | None = None,
) -> list[str]:
    """Find TypeScript source files across ``.ts`` and ``.tsx`` extensions."""
    return find_source_files(path, [".ts", ".tsx"], runtime=runtime)


def find_tsx_files(path: str | Path, *, runtime: RuntimeContext | None = None) -> list[str]:
    return find_source_files(path, [".tsx"], runtime=runtime)


def find_sql_files(path: str | Path, *, runtime: RuntimeContext | None = None) -> list[str]:
    """Find ``.sql`` source files (migrations, schema dumps, seed scripts).

    No language plugin lists ``.sql`` in its ``extensions``, so this is the only
    way to reach SQL text through the discovery layer: a check gated on the
    extension is unreachable from any ``file_finder`` feed. The TypeScript
    plugin's RLS-bypass check uses it for exactly that reason.
    """
    return find_source_files(path, [".sql"], runtime=runtime)


def find_js_ts_and_tsx_files(
    path: str | Path,
    *,
    runtime: RuntimeContext | None = None,
) -> list[str]:
    """Find JavaScript + TypeScript source files across common extensions."""
    exts = [".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"]
    return find_source_files(path, exts, runtime=runtime)


def find_py_files(path: str | Path, *, runtime: RuntimeContext | None = None) -> list[str]:
    return find_source_files(path, [".py"], runtime=runtime)


__all__ = [
    "DEFAULT_EXCLUSIONS",
    "SourceDiscoveryOptions",
    "collect_exclude_dirs",
    "collect_gitignore_exclude_paths",
    "get_gitignore_exclude_relpaths",
    "set_exclusions",
    "get_exclusions",
    "set_respect_gitignore",
    "get_respect_gitignore",
    "enable_file_cache",
    "disable_file_cache",
    "file_cache_scope",
    "is_file_cache_enabled",
    "read_file_text",
    "read_file_text_result",
    "clear_source_file_cache_for_tests",
    "find_source_files",
    "find_ts_and_tsx_files",
    "find_tsx_files",
    "find_sql_files",
    "find_js_ts_and_tsx_files",
    "find_py_files",
]
