"""Rust file context, production-file indexes, and workspace dependency aliases."""

from __future__ import annotations

import functools
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from amussis.base.discovery.file_paths import rel, resolve_path
from amussis.base.discovery.paths import get_project_root
from amussis.base.discovery.source import (
    SourceDiscoveryOptions,
    find_source_files,
    get_exclusions,
)
from amussis.languages.rust.support_manifest import (
    _read_manifest_data,
    find_manifest_dir,
    find_workspace_root,
    normalize_crate_name,
    read_library_crate_name,
    read_package_name,
)


@dataclass(frozen=True)
class RustFileContext:
    """Filesystem context required to resolve a Rust source file's module paths."""

    source_file: Path
    manifest_dir: Path
    package_name: str | None
    crate_name: str | None
    source_root: Path
    root_files: tuple[Path, ...]
    module_segments: tuple[str, ...]


@dataclass(frozen=True)
class RustProductionFileIndex:
    """Precomputed lookup tables for production-file resolution."""

    project_root: Path
    by_absolute: dict[str, str]
    by_lexical_absolute: dict[str, str]
    by_relative: dict[str, str]


RUST_FILE_EXCLUSIONS = ["target", ".git", "node_modules", "vendor"]


def find_rust_files(path: Path | str) -> list[str]:
    """Find Rust source files under path."""
    return find_source_files(
        path,
        [".rs"],
        SourceDiscoveryOptions(exclusions=tuple(RUST_FILE_EXCLUSIONS)),
    )


def build_production_file_index(
    production_files: set[str],
    *,
    project_root: Path | None = None,
) -> RustProductionFileIndex:
    """Return cached O(1) absolute/relative production-file lookups."""
    root = (project_root or get_project_root()).resolve()
    return _build_production_file_index_cached(
        str(root),
        tuple(sorted(production_files)),
    )


@functools.lru_cache(maxsize=16)
def _build_production_file_index_cached(
    project_root: str,
    production_files: tuple[str, ...],
) -> RustProductionFileIndex:
    """Resolve one stable production scope once per project root.

    Rust import mapping asks for the same index once per ``use`` specification.
    Resolving every production path on each call turns coverage analysis into a
    filesystem-stat storm on large workspaces, despite the index being
    immutable for the duration of a scan.
    """
    root = Path(project_root)
    by_absolute: dict[str, str] = {}
    by_lexical_absolute: dict[str, str] = {}
    by_relative: dict[str, str] = {}
    for production_file in production_files:
        prod_path = Path(production_file)
        lexical = prod_path if prod_path.is_absolute() else root / prod_path
        resolved = (
            prod_path.resolve() if prod_path.is_absolute() else (root / prod_path).resolve()
        )
        by_lexical_absolute.setdefault(str(lexical.absolute()), production_file)
        resolved_str = str(resolved)
        by_absolute.setdefault(resolved_str, production_file)
        try:
            rel_path = rel(resolved, project_root=root)
        except (TypeError, ValueError, OSError):
            rel_path = None
        if rel_path is not None:
            by_relative.setdefault(rel_path, production_file)
    return RustProductionFileIndex(
        project_root=root,
        by_absolute=by_absolute,
        by_lexical_absolute=by_lexical_absolute,
        by_relative=by_relative,
    )


def build_workspace_package_index(scan_root: Path | None = None) -> dict[str, Path]:
    """Return local crate-name -> Cargo manifest dir for the active project root."""
    root = find_workspace_root(scan_root) if scan_root is not None else get_project_root()
    exclusions = tuple(get_exclusions())
    return _build_workspace_package_index_cached(root, exclusions)


@functools.lru_cache(maxsize=8)
def _build_workspace_package_index_cached(
    root: Path,
    runtime_exclusions: tuple[str, ...],
) -> dict[str, Path]:
    """Cached inner implementation of workspace package index building."""
    packages: dict[str, Path] = {}
    manifests = find_source_files(
        root,
        ["Cargo.toml"],
        SourceDiscoveryOptions(
            exclusions=tuple(RUST_FILE_EXCLUSIONS),
            extra_exclusions=runtime_exclusions,
        ),
    )
    for manifest_path in manifests:
        manifest = Path(resolve_path(manifest_path))
        if manifest.name != "Cargo.toml":
            continue
        manifest_dir = manifest.parent.resolve()
        for name in {
            read_package_name(manifest_dir),
            read_library_crate_name(manifest_dir),
        }:
            if name:
                packages[name] = manifest_dir
    return packages


def build_local_dependency_alias_index(
    manifest_dir: Path,
    package_index: dict[str, Path] | None = None,
) -> dict[str, Path]:
    """Map local dependency aliases usable from one manifest to their crate roots."""
    normalized_manifest_dir = manifest_dir.resolve()
    workspace_root = find_workspace_root(normalized_manifest_dir)
    package_index = package_index or build_workspace_package_index(workspace_root)
    package_index_items = tuple(
        sorted((name, str(path.resolve())) for name, path in package_index.items())
    )
    return _build_local_dependency_alias_index_cached(
        normalized_manifest_dir,
        workspace_root,
        package_index_items,
    )


@functools.lru_cache(maxsize=64)
def _build_local_dependency_alias_index_cached(
    normalized_manifest_dir: Path,
    workspace_root: Path,
    package_index_items: tuple[tuple[str, str], ...],
) -> dict[str, Path]:
    """Cached implementation of local dependency alias extraction.

    Keying on primitive tuples keeps the cache hashable while preserving exact
    package_index state for correctness.
    """
    package_index: dict[str, Path] = {
        name: Path(manifest_dir)
        for name, manifest_dir in package_index_items
    }
    workspace_aliases = _workspace_dependency_alias_index(workspace_root, package_index)
    aliases: dict[str, Path] = {}
    data = _read_manifest_data(normalized_manifest_dir)
    for alias, dependency in _iter_dependency_entries(data):
        alias_name = normalize_crate_name(alias)
        if not alias_name or not isinstance(dependency, dict):
            continue
        resolved = _resolve_local_dependency_entry(
            alias_name=alias_name,
            dependency=dependency,
            base_dir=normalized_manifest_dir,
            package_index=package_index,
            workspace_aliases=workspace_aliases,
        )
        if resolved is not None:
            aliases[alias_name] = resolved
    return aliases


def _workspace_dependency_alias_index(
    workspace_root: Path,
    package_index: dict[str, Path],
) -> dict[str, Path]:
    data = _read_manifest_data(workspace_root)
    workspace = data.get("workspace")
    if not isinstance(workspace, dict):
        return {}
    dependencies = workspace.get("dependencies")
    if not isinstance(dependencies, dict):
        return {}

    aliases: dict[str, Path] = {}
    for alias, dependency in dependencies.items():
        alias_name = normalize_crate_name(alias)
        if not alias_name or not isinstance(dependency, dict):
            continue
        resolved = _resolve_local_dependency_entry(
            alias_name=alias_name,
            dependency=dependency,
            base_dir=workspace_root,
            package_index=package_index,
            workspace_aliases={},
        )
        if resolved is not None:
            aliases[alias_name] = resolved
    return aliases


def _section_dependency_entries(mapping: dict[str, Any]) -> list[tuple[str, Any]]:
    entries: list[tuple[str, Any]] = []
    for section_name in ("dependencies", "dev-dependencies", "build-dependencies"):
        section = mapping.get(section_name)
        if isinstance(section, dict):
            entries.extend((str(name), value) for name, value in section.items())
    return entries


def _iter_dependency_entries(data: dict[str, Any]) -> list[tuple[str, Any]]:
    entries = _section_dependency_entries(data)
    target = data.get("target")
    if not isinstance(target, dict):
        return entries
    for target_section in target.values():
        if isinstance(target_section, dict):
            entries.extend(_section_dependency_entries(target_section))
    return entries


def _resolve_path_dependency(path_value: object, base_dir: Path) -> Path | None:
    if not isinstance(path_value, str) or not path_value.strip():
        return None
    candidate = (base_dir / path_value).resolve()
    if (candidate / "Cargo.toml").is_file():
        return candidate
    return None


def _resolve_workspace_alias(
    alias_name: str,
    dependency: dict[str, Any],
    package_index: dict[str, Path],
    workspace_aliases: dict[str, Path],
) -> Path | None:
    package_name = normalize_crate_name(dependency.get("package"))
    if package_name and package_name in package_index:
        return package_index[package_name]
    return workspace_aliases.get(alias_name)


def _resolve_package_dependency(
    dependency: dict[str, Any],
    package_index: dict[str, Path],
) -> Path | None:
    package_name = normalize_crate_name(dependency.get("package"))
    if package_name and package_name in package_index and dependency.get("path") is not None:
        return package_index[package_name]
    return None


def _resolve_local_dependency_entry(
    alias_name: str,
    dependency: dict[str, Any],
    *,
    base_dir: Path,
    package_index: dict[str, Path],
    workspace_aliases: dict[str, Path],
) -> Path | None:
    resolved = _resolve_path_dependency(dependency.get("path"), base_dir)
    if resolved is not None:
        return resolved
    if dependency.get("workspace") is True:
        return _resolve_workspace_alias(
            alias_name, dependency, package_index, workspace_aliases
        )
    return _resolve_package_dependency(dependency, package_index)


def describe_rust_file(source_file: str | Path) -> RustFileContext:
    """Build resolution context for a Rust source file."""
    return _describe_rust_file_cached(
        str(source_file),
        get_project_root().resolve(),
    )


def _resolve_rust_rel_path(source: Path, manifest_dir: Path) -> Path:
    try:
        return source.relative_to(manifest_dir)
    except ValueError:
        return Path(source.name)


def _build_rs_rust_context(
    source: Path, manifest_dir: Path, package_name: str | None
) -> RustFileContext:
    return RustFileContext(
        source_file=source,
        manifest_dir=manifest_dir,
        package_name=package_name,
        crate_name=normalize_crate_name(package_name or manifest_dir.name),
        source_root=manifest_dir,
        root_files=(manifest_dir / "build.rs",),
        module_segments=(),
    )


def _bin_rust_context(
    source: Path,
    manifest_dir: Path,
    package_name: str | None,
    parts: tuple[str, ...],
) -> RustFileContext:
    bin_name = Path(parts[2]).stem
    bin_dir = manifest_dir / "src" / "bin" / bin_name
    module_segments = (
        () if len(parts) == 3 else _module_segments_from_rel(Path(*parts[3:]))
    )
    return RustFileContext(
        source_file=source,
        manifest_dir=manifest_dir,
        package_name=package_name,
        crate_name=normalize_crate_name(bin_name),
        source_root=bin_dir,
        root_files=(
            manifest_dir / "src" / "bin" / f"{bin_name}.rs",
            bin_dir / "main.rs",
        ),
        module_segments=module_segments,
    )


def _src_rust_context(
    source: Path,
    manifest_dir: Path,
    package_name: str | None,
    library_crate_name: str | None,
    rel_to_manifest: Path,
    parts: tuple[str, ...],
) -> RustFileContext:
    crate_name = (
        package_name
        if rel_to_manifest == Path("src/main.rs")
        else library_crate_name
    )
    return RustFileContext(
        source_file=source,
        manifest_dir=manifest_dir,
        package_name=package_name,
        crate_name=crate_name,
        source_root=manifest_dir / "src",
        root_files=(
            manifest_dir / "src" / "lib.rs",
            manifest_dir / "src" / "main.rs",
        ),
        module_segments=_module_segments_from_rel(Path(*parts[1:])),
    )


def _bucket_rust_context(
    source: Path,
    manifest_dir: Path,
    package_name: str | None,
    parts: tuple[str, ...],
) -> RustFileContext:
    root_name = Path(parts[1]).stem
    bucket = parts[0]
    root_dir = manifest_dir / bucket / root_name
    module_segments = (
        () if len(parts) == 2 else _module_segments_from_rel(Path(*parts[2:]))
    )
    return RustFileContext(
        source_file=source,
        manifest_dir=manifest_dir,
        package_name=package_name,
        crate_name=normalize_crate_name(root_name),
        source_root=root_dir,
        root_files=(
            manifest_dir / bucket / f"{root_name}.rs",
            root_dir / "main.rs",
        ),
        module_segments=module_segments,
    )


def _fallback_rust_context(
    source: Path, manifest_dir: Path, package_name: str | None
) -> RustFileContext:
    return RustFileContext(
        source_file=source,
        manifest_dir=manifest_dir,
        package_name=package_name,
        crate_name=package_name,
        source_root=source.parent,
        root_files=(source,),
        module_segments=(),
    )


@functools.lru_cache(maxsize=4096)
def _describe_rust_file_cached(
    source_file: str,
    project_root: Path,
) -> RustFileContext:
    source = Path(
        resolve_path(source_file, project_root=project_root)
    ).resolve()
    manifest_dir = find_manifest_dir(source) or project_root
    package_name = read_package_name(manifest_dir)
    library_crate_name = read_library_crate_name(manifest_dir)
    rel_to_manifest = _resolve_rust_rel_path(source, manifest_dir)
    parts = rel_to_manifest.parts

    if rel_to_manifest == Path("build.rs"):
        return _build_rs_rust_context(source, manifest_dir, package_name)
    if parts[:2] == ("src", "bin") and len(parts) >= 3:
        return _bin_rust_context(source, manifest_dir, package_name, parts)
    if parts[:1] == ("src",):
        return _src_rust_context(
            source,
            manifest_dir,
            package_name,
            library_crate_name,
            rel_to_manifest,
            parts,
        )
    if parts[:1] in {("tests",), ("examples",), ("benches",)} and len(parts) >= 2:
        return _bucket_rust_context(source, manifest_dir, package_name, parts)
    return _fallback_rust_context(source, manifest_dir, package_name)


def _module_segments_from_rel(rel_path: Path) -> tuple[str, ...]:
    parts = list(rel_path.parts)
    if not parts:
        return ()
    filename = parts[-1]
    if filename in {"lib.rs", "main.rs"} and len(parts) == 1:
        return ()
    if filename == "mod.rs":
        return tuple(parts[:-1])
    if filename.endswith(".rs"):
        return tuple(parts[:-1] + [Path(filename).stem])
    return tuple(parts)


_LAZY_RESOLUTION_EXPORTS = (
    "match_production_candidate",
    "resolve_barrel_targets",
    "resolve_include_file",
    "resolve_mod_declaration",
    "resolve_use_spec",
)


def __getattr__(name: str) -> Any:
    if name not in _LAZY_RESOLUTION_EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    value = getattr(
        importlib.import_module("amussis.languages.rust.support_resolve"),
        name,
    )
    globals()[name] = value
    return value
