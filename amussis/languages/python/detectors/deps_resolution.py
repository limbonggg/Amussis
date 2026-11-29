"""Python import-resolution policy helpers used by dependency detectors."""

from __future__ import annotations

from pathlib import Path

from amussis.base.discovery.paths import get_project_root
from amussis.languages.python.source_roots import declared_source_roots


# --- Scan-scoped filesystem-resolution cache ---------------------------------
# Import resolution issues thousands of ``Path.resolve()`` / ``get_project_root()``
# calls per scan against a filesystem that does not change while a dependency
# graph is built. Caching those results for the duration of one build removes the
# dominant per-import syscall cost. The cache is enabled only around
# ``build_dep_graph`` so direct callers (unit tests, other detectors) always
# observe fresh filesystem state; it is cleared on both entry and exit.
#
# ``_target_cache`` memoizes ``try_resolve_path`` itself, not just ``.resolve()``.
# Resolution retries the same candidate bases once per importing file (the scan
# root, its ``src`` sibling, every ancestor up to the root, the declared source
# roots), so a real corpus asks the filesystem the same question thousands of
# times: on the bench corpus ``build_dep_graph`` made ~24.7k ``is_file`` calls
# for 562 distinct candidate bases. Memoizing them took the build from 359 ms to
# 208 ms (-42%). The value is ``str | None`` and a cached ``None`` (unresolvable)
# is as meaningful as a hit, so lookups use ``in`` rather than a ``None`` check.
_resolve_cache: dict[str, Path] = {}
_project_root_cache: list[Path] = []
_target_cache: dict[str, str | None] = {}
_cache_depth = 0


class resolution_cache_scope:
    """Enable the import-resolution cache for one dependency-graph build."""

    def __enter__(self) -> "resolution_cache_scope":
        global _cache_depth
        _cache_depth += 1
        if _cache_depth == 1:
            _resolve_cache.clear()
            _project_root_cache.clear()
            _target_cache.clear()
        return self

    def __exit__(self, *exc_info: object) -> None:
        global _cache_depth
        _cache_depth -= 1
        if _cache_depth == 0:
            _resolve_cache.clear()
            _project_root_cache.clear()
            _target_cache.clear()


def _cached_resolve(path: Path) -> Path:
    """Return ``path.resolve()``, memoized while the cache scope is active."""
    if _cache_depth == 0:
        return path.resolve()
    key = str(path)
    cached = _resolve_cache.get(key)
    if cached is None:
        cached = path.resolve()
        _resolve_cache[key] = cached
    return cached


def _cached_project_root() -> Path:
    """Return ``get_project_root()``, memoized while the cache scope is active."""
    if _cache_depth == 0:
        return get_project_root()
    if not _project_root_cache:
        _project_root_cache.append(get_project_root())
    return _project_root_cache[0]


def resolve_python_from_import(
    module_path: str,
    import_names: str,
    source_file: str,
    scan_root: Path,
) -> list[str]:
    """Resolve a ``from X import Y`` statement to one or more file paths."""
    source = (
        Path(source_file)
        if Path(source_file).is_absolute()
        else _cached_project_root() / source_file
    )
    source_dir = source.parent
    scan_root_path = Path(scan_root) if not isinstance(scan_root, Path) else scan_root

    dots_only = all(ch == "." for ch in module_path)
    if dots_only:
        dots = len(module_path)
        base = source_dir
        for _ in range(dots - 1):
            base = base.parent

        results: list[str] = []
        names = [name.strip().split()[0] for name in import_names.split(",")]
        for name in names:
            if not name or name.startswith("(") or name.startswith("#"):
                continue
            cleaned = name.strip("()")
            if not cleaned:
                continue
            target = try_resolve_path(base / cleaned)
            if target:
                results.append(target)

        if not results:
            target = try_resolve_path(base)
            if target:
                results.append(target)
        return results

    results = []
    target = resolve_python_import(module_path, source_file, scan_root_path)
    if import_names:
        names = [name.strip().split()[0] for name in import_names.split(",")]
        for name in names:
            cleaned = name.strip("()")
            if not cleaned:
                continue
            submodule = resolve_python_import(
                f"{module_path}.{cleaned}",
                source_file,
                scan_root_path,
            )
            if submodule:
                results.append(submodule)
    if target:
        results.append(target)
    return results


def resolve_python_import(
    module_path: str,
    source_file: str,
    scan_root: Path,
) -> str | None:
    """Resolve a Python import module path to a project file."""
    source = (
        Path(source_file)
        if Path(source_file).is_absolute()
        else _cached_project_root() / source_file
    )
    source_dir = source.parent
    scan_root_path = Path(scan_root) if not isinstance(scan_root, Path) else scan_root
    if module_path.startswith("."):
        return resolve_relative_import(module_path, source_dir)
    resolved = resolve_absolute_import(module_path, scan_root_path)
    if resolved:
        return resolved
    # Executing a flat script adds its directory to sys.path, so its sibling
    # imports resolve. Regular packages require an explicit leading dot.
    if not (source_dir / "__init__.py").is_file():
        sibling = try_resolve_path(source_dir.joinpath(*module_path.split(".")))
        if sibling:
            return sibling
    return _resolve_package_qualified_import(module_path, source_dir, scan_root_path)


def _resolve_package_qualified_import(
    module_path: str, source_dir: Path, scan_root: Path
) -> str | None:
    """Resolve a package's own qualified name when scanning its enclosing tree.

    Nested source roots need not coincide with the scan root. Regular and
    namespace packages can use their own qualified name. Consider only named
    ancestors inside the active roots, without guessing unrelated siblings.
    """
    parts = module_path.split(".")
    candidates: set[str] = set()
    package = _cached_resolve(source_dir)
    roots = []
    for root in (scan_root, _cached_project_root()):
        resolved_root = _cached_resolve(root)
        if package.is_relative_to(resolved_root):
            roots.append(resolved_root)
    if not roots:
        return None
    boundary = min(roots, key=lambda root: len(root.parts))
    while True:
        if package.name == parts[0]:
            resolved = try_resolve_path(package.parent.joinpath(*parts))
            if resolved:
                candidates.add(resolved)
        if package == boundary:
            break
        package = package.parent
    if len(candidates) == 1:
        return next(iter(candidates))
    return None


def resolve_relative_import(module_path: str, source_dir: Path) -> str | None:
    """Resolve a relative import path starting from the source file directory."""
    dots = 0
    for ch in module_path:
        if ch == ".":
            dots += 1
        else:
            break
    remainder = module_path[dots:]

    base = source_dir
    for _ in range(dots - 1):
        base = base.parent

    target_base = base
    if remainder:
        for part in remainder.split("."):
            target_base = target_base / part
    return try_resolve_path(target_base)


def candidate_source_roots(scan_root: Path) -> list[Path]:
    """Return the roots an absolute import may resolve against, in priority order.

    The scan root and the project root are each tried with and without a ``src``
    prefix, so absolute imports resolve under both the flat and ``src`` layouts.
    Flat roots are tried before ``src`` roots, so this is strictly additive: any
    import that resolved before resolves to the same file, and only
    previously-unresolved ``src``-layout imports gain an edge. Duplicate roots
    (common when the scan root is the project root) are collapsed.
    """
    flat_roots = [_cached_resolve(scan_root), _cached_project_root()]
    roots: list[Path] = []
    for candidate in (*flat_roots, *(root / "src" for root in flat_roots)):
        if candidate not in roots:
            roots.append(candidate)
    return roots


def resolve_absolute_import(
    module_path: str,
    scan_root: Path,
    source_dir: Path | None = None,
) -> str | None:
    """Resolve an absolute import within scan root, source-file package roots, then project root.

    Each candidate source root (see :func:`candidate_source_roots`) is tried in
    priority order, covering flat and ``src`` layouts, then each ancestor of the
    importing file up to the scan root (service-rooted absolute imports in
    multi-root repositories), then any pyproject-declared source roots
    (``pythonpath``/``python_source_roots``/``mypy_path``).
    """
    parts = module_path.split(".")
    scan_base = _cached_resolve(scan_root)
    candidates: list[Path] = [scan_base, scan_base / "src"]
    if source_dir is not None:
        anchor = _cached_resolve(source_dir)
        while True:
            if anchor not in candidates:
                candidates.append(anchor)
            if anchor == scan_base or anchor.parent == anchor:
                break
            anchor = anchor.parent
    project_root = _cached_project_root()
    if project_root not in candidates:
        candidates.append(project_root)
    candidates.append(project_root / "src")
    for declared in declared_source_roots(str(project_root)):
        root = project_root / declared
        if root not in candidates:
            candidates.append(root)
    for base in candidates:
        target_base = base
        for part in parts:
            target_base = target_base / part
        resolved = try_resolve_path(target_base)
        if resolved:
            return resolved
    return None


def try_resolve_path(target_base: Path) -> str | None:
    """Try to resolve module base to ``.py`` or package ``__init__.py`` path.

    Memoized while :class:`resolution_cache_scope` is active: one dependency-graph
    build asks the same candidate base repeatedly and the tree does not change
    mid-build. Outside the scope every call stats the filesystem, so callers that
    mutate the tree between calls (unit tests, ``move``/``fix``) stay correct.
    """
    if _cache_depth:
        key = str(target_base)
        if key in _target_cache:
            return _target_cache[key]
        resolved = _try_resolve_path_uncached(target_base)
        _target_cache[key] = resolved
        return resolved
    return _try_resolve_path_uncached(target_base)

def _try_resolve_path_uncached(target_base: Path) -> str | None:
    """Resolve *target_base* against the filesystem, without the build-scope memo."""
    candidate = Path(str(target_base) + ".py")
    if candidate.is_file():
        return str(_cached_resolve(candidate))

    candidate = target_base / "__init__.py"
    if candidate.is_file():
        return str(_cached_resolve(candidate))

    if target_base.is_dir():
        init_path = target_base / "__init__.py"
        if init_path.is_file():
            return str(_cached_resolve(init_path))

    return None


__all__ = [
    "candidate_source_roots",
    "resolve_absolute_import",
    "resolve_python_from_import",
    "resolve_python_import",
    "resolve_relative_import",
    "try_resolve_path",
]
