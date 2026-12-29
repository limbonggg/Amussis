"""Orphaned file detection: files with zero importers that aren't entry points."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from amussis.base.discovery.file_paths import count_lines, rel, resolve_path

from ._orphaned.nuxt import (
    NuxtUsageIndex,
    build_nuxt_usage_index,
    detect_nuxt_project,
    is_nuxt_convention_entry,
    nuxt_auto_import_names,
    path_within_root,
)

_DUNDER_ALL_RE = re.compile(r"^__all__\s*[:=]", re.MULTILINE)


_NEXTJS_APP_DIR_CONVENTIONS: set[str] = {
    "page",
    "layout",
    "loading",
    "error",
    "not-found",
    "global-error",
    "route",
    "template",
    "default",
    "opengraph-image",
    "twitter-image",
    "sitemap",
    "robots",
    "icon",
    "apple-icon",
}

_NEXTJS_ROOT_CONVENTIONS: set[str] = {
    "middleware",
    "proxy",
    "instrumentation",
    "instrumentation-client",
}

_NEXTJS_EXTENSIONS: set[str] = {".ts", ".tsx", ".js", ".jsx"}

_STATAMIC_EXTENSION_DIRECTORIES = {
    "Actions",
    "Dictionaries",
    "Fieldtypes",
    "Modifiers",
    "Scopes",
    "Tags",
    "Widgets",
}


def _detect_statamic_project(path: Path) -> bool:
    """Recognize installed Statamic projects without exempting other PHP apps."""
    try:
        composer = json.loads((path / "composer.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    if not isinstance(composer, dict):
        return False
    return any(
        isinstance(composer.get(section), dict)
        and "statamic/cms" in composer[section]
        for section in ("require", "require-dev")
    )


def _is_statamic_convention_entry(rel_path: str) -> bool:
    parts = Path(rel_path).parts
    return (
        len(parts) >= 3
        and parts[0] == "app"
        and parts[1] in _STATAMIC_EXTENSION_DIRECTORIES
        and Path(rel_path).suffix == ".php"
    )


_REACT_ROUTER_ROUTE_DIRS: tuple[str, ...] = ("routes",)

_REACT_ROUTER_CONVENTIONS: set[str] = {
    "root",
    "entry.client",
    "entry.server",
}

_REACT_ROUTER_CONFIGS: tuple[str, ...] = (
    "react-router.config.js",
    "react-router.config.mjs",
    "react-router.config.ts",
    "remix.config.js",
    "remix.config.mjs",
    "remix.config.ts",
)


def _detect_react_router_project(path: Path) -> bool:
    """Return True if the scan root looks like a React Router or Remix project.

    A config file is the cheap signal. Failing that, the dependency is checked,
    because the framework's own template ships a Vite config rather than a
    react-router.config file.
    """
    for name in _REACT_ROUTER_CONFIGS:
        if (path / name).exists():
            return True

    package_json = path / "package.json"
    if package_json.exists():
        try:
            text = package_json.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        return '"@react-router/' in text or '"@remix-run/' in text
    return False


def _is_react_router_convention_entry(rel_path: str) -> bool:
    """Return True if *rel_path* is a React Router / Remix convention file.

    Route modules and the framework entry points have no importers by design —
    the router loads them from the filesystem — so reporting them as orphaned
    is a false positive on every project of this shape.
    """
    p = Path(rel_path)
    if p.suffix not in _NEXTJS_EXTENSIONS:
        return False

    parts = p.parts

    for routes_dir in _REACT_ROUTER_ROUTE_DIRS:
        if routes_dir in parts[:-1]:
            return True

    if p.stem in _REACT_ROUTER_CONVENTIONS and len(parts) <= 3:
        return True

    return False


def _detect_nextjs_project(path: Path) -> bool:
    """Return True if this directory declares a Next.js project."""
    for name in ("next.config.js", "next.config.mjs", "next.config.ts"):
        if (path / name).is_file():
            return True
    return False


def _nextjs_project_root(directory: Path, cache: dict[Path, Path | None]) -> Path | None:
    """Find the nearest Next config without crossing another package boundary."""
    visited: list[Path] = []
    root: Path | None = None
    current = directory
    while current not in cache:
        visited.append(current)
        if _detect_nextjs_project(current):
            root = current
            break
        if (current / "package.json").is_file() or current.parent == current:
            root = None
            break
        current = current.parent
    else:
        root = cache[current]
    for parent in visited:
        cache[parent] = root
    return root


def _is_nextjs_root_convention(stem: str, parts: tuple[str, ...]) -> bool:
    if stem not in _NEXTJS_ROOT_CONVENTIONS:
        return False
    return len(parts) == 1 or (len(parts) == 2 and parts[0] == "src")


def _nextjs_app_depth(parts: tuple[str, ...]) -> int:
    if parts[:1] == ("app",):
        return 1
    if parts[:2] == ("src", "app"):
        return 2
    return 0


def _is_nextjs_app_convention(stem: str, parts: tuple[str, ...]) -> bool:
    app_depth = _nextjs_app_depth(parts)
    if not app_depth or stem not in _NEXTJS_APP_DIR_CONVENTIONS:
        return False
    return not any(part.startswith("_") for part in parts[app_depth:-1])


def _is_nextjs_convention_entry(rel_path: str) -> bool:
    """Return True if *rel_path* is a Next.js App Router convention file.

    Checks:
    - Files with convention names inside ``app/`` or ``src/app/``
    - Root-level convention files (middleware, proxy, instrumentation)
    """
    p = Path(rel_path)
    if p.suffix not in _NEXTJS_EXTENSIONS:
        return False
    if _is_nextjs_root_convention(p.stem, p.parts):
        return True
    return _is_nextjs_app_convention(p.stem, p.parts)


@dataclass
class OrphanedDetectionOptions:
    """Optional behavior flags for orphaned-file detection."""

    extra_entry_patterns: list[str] | None = None
    extra_barrel_names: set[str] | None = None
    dynamic_import_finder: Callable[[Path, list[str]], set[str]] | None = None
    alias_resolver: Callable[[str], str] | None = None
    detect_frameworks: bool = True


def _has_dunder_all(filepath: str) -> bool:
    """Return True if the file defines ``__all__``, signaling a public API surface."""
    try:
        text = Path(filepath).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return _DUNDER_ALL_RE.search(text) is not None


def _resolve_dynamic_target(
    target: str, alias_resolver: Callable[[str], str] | None
) -> str:
    resolved = alias_resolver(target) if alias_resolver else target
    return resolved.lstrip("./")


def _target_matches_name(resolved: str, name_no_ext: str, r: str) -> bool:
    if resolved == name_no_ext or resolved == r:
        return True
    return name_no_ext.endswith("/" + resolved) or name_no_ext.endswith(resolved)


def _target_matches_suffix(resolved: str, stem: str, basename: str) -> bool:
    if resolved.endswith("/" + stem) or resolved == stem:
        return True
    return resolved.endswith("/" + basename)


def _is_dynamically_imported(
    filepath: str,
    dynamic_targets: set[str],
    alias_resolver: Callable[[str], str] | None = None,
) -> bool:
    """Check if a file is referenced by any dynamic/side-effect import."""
    r = rel(filepath)
    name_no_ext = str(Path(r).with_suffix(""))
    basename = Path(filepath).name
    stem = Path(basename).stem

    for target in dynamic_targets:
        resolved = _resolve_dynamic_target(target, alias_resolver)
        if _target_matches_name(resolved, name_no_ext, r):
            return True
        if _target_matches_suffix(resolved, stem, basename):
            return True

    return False


@dataclass
class _OrphanScanContext:
    path: Path
    options: OrphanedDetectionOptions
    entry_patterns: list[str]
    barrel_names: set[str]
    dynamic_targets: set[str]
    is_statamic: bool
    is_nuxt: bool
    scan_root: Path
    nextjs_roots: dict[Path, Path | None]
    nuxt_usage: NuxtUsageIndex | None = None

    def _is_statamic_entry(self, r: str) -> bool:
        return self.is_statamic and _is_statamic_convention_entry(r)

    def _is_configured_entry(self, filepath: str, r: str) -> bool:
        if any(p in r for p in self.entry_patterns):
            return True
        return Path(filepath).name in self.barrel_names

    def _is_nextjs_entry(self, filepath: str) -> bool:
        if not self.options.detect_frameworks:
            return False
        source = Path(resolve_path(filepath))
        project_root = _nextjs_project_root(source.parent, self.nextjs_roots)
        if not project_root:
            return False
        return _is_nextjs_convention_entry(str(source.relative_to(project_root)))

    def _is_nuxt_entry(self, filepath: str, r: str) -> bool:
        if not self.is_nuxt:
            return False
        nuxt_rel = path_within_root(filepath, self.scan_root, r)
        if is_nuxt_convention_entry(nuxt_rel):
            return True
        auto_import_names = nuxt_auto_import_names(nuxt_rel, filepath)
        if auto_import_names is None:
            return False
        if self.nuxt_usage is None:
            self.nuxt_usage = build_nuxt_usage_index(self.path)
        resolved_path = str(Path(filepath).resolve())
        return self.nuxt_usage.is_used_outside(auto_import_names, resolved_path)

    def _is_dynamic_entry(self, filepath: str) -> bool:
        if not self.dynamic_targets:
            return False
        return _is_dynamically_imported(
            filepath, self.dynamic_targets, self.options.alias_resolver
        )

    def is_skipped(self, filepath: str, r: str) -> bool:
        if self._is_statamic_entry(r):
            return True
        if self._is_configured_entry(filepath, r):
            return True
        if self._is_nextjs_entry(filepath):
            return True
        if self._is_nuxt_entry(filepath, r):
            return True
        if self._is_dynamic_entry(filepath):
            return True
        return _has_dunder_all(filepath)


def _is_trivial_graph_entry(
    entry: dict, filepath: str, extensions: list[str]
) -> bool:
    if entry["importer_count"] > 0 or entry.get("is_entry_point") is True:
        return True
    return not any(filepath.endswith(ext) for ext in extensions)


def _safe_line_count(filepath: str) -> int:
    try:
        return count_lines(Path(filepath))
    except (OSError, UnicodeDecodeError):
        return 0


def _build_orphan_scan_context(
    path: Path,
    extensions: list[str],
    options: OrphanedDetectionOptions | None,
) -> _OrphanScanContext:
    resolved_options = options or OrphanedDetectionOptions()
    all_entry_patterns = resolved_options.extra_entry_patterns or []
    all_barrel_names = resolved_options.extra_barrel_names or set()
    dynamic_import_finder = resolved_options.dynamic_import_finder
    detect_frameworks = resolved_options.detect_frameworks
    nextjs_roots: dict[Path, Path | None] = {}
    is_nuxt = detect_frameworks and detect_nuxt_project(path)
    is_statamic = detect_frameworks and _detect_statamic_project(path)
    scan_root = path.resolve()
    dynamic_targets = (
        dynamic_import_finder(path, extensions) if dynamic_import_finder else set()
    )
    return _OrphanScanContext(
        path=path,
        options=resolved_options,
        entry_patterns=all_entry_patterns,
        barrel_names=all_barrel_names,
        dynamic_targets=dynamic_targets,
        is_statamic=is_statamic,
        is_nuxt=is_nuxt,
        scan_root=scan_root,
        nextjs_roots=nextjs_roots,
    )


def detect_orphaned_files(
    path: Path,
    graph: dict,
    extensions: list[str],
    options: OrphanedDetectionOptions | None = None,
) -> tuple[list[dict], int]:
    """Find files with zero importers that aren't known entry points."""
    scan_context = _build_orphan_scan_context(path, extensions, options)

    total_files = len(graph)
    entries = []
    for filepath, entry in graph.items():
        if _is_trivial_graph_entry(entry, filepath, extensions):
            continue
        r = rel(filepath)
        if scan_context.is_skipped(filepath, r):
            continue
        loc = _safe_line_count(filepath)
        if loc < 10:
            continue
        entries.append(
            {
                "file": filepath,
                "loc": loc,
                "import_count": entry.get("import_count", 0),
            }
        )

    return sorted(entries, key=lambda e: (-e["loc"], e["file"])), total_files
