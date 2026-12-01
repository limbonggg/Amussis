"""Rust filesystem resolution, production indexes, and module targets."""

from __future__ import annotations

import functools
from collections.abc import Callable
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
from amussis.languages.rust.support_text import (
    _normalize_use_spec,
    iter_mod_targets,
    iter_pub_use_specs,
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


def _iter_dependency_entries(data: dict[str, Any]) -> list[tuple[str, Any]]:
    entries: list[tuple[str, Any]] = []
    for section_name in ("dependencies", "dev-dependencies", "build-dependencies"):
        section = data.get(section_name)
        if isinstance(section, dict):
            entries.extend((str(name), value) for name, value in section.items())
    target = data.get("target")
    if isinstance(target, dict):
        for target_section in target.values():
            if not isinstance(target_section, dict):
                continue
            for section_name in ("dependencies", "dev-dependencies", "build-dependencies"):
                section = target_section.get(section_name)
                if isinstance(section, dict):
                    entries.extend((str(name), value) for name, value in section.items())
    return entries


def _resolve_local_dependency_entry(
    alias_name: str,
    dependency: dict[str, Any],
    *,
    base_dir: Path,
    package_index: dict[str, Path],
    workspace_aliases: dict[str, Path],
) -> Path | None:
    path_value = dependency.get("path")
    if isinstance(path_value, str) and path_value.strip():
        candidate = (base_dir / path_value).resolve()
        if (candidate / "Cargo.toml").is_file():
            return candidate

    if dependency.get("workspace") is True:
        package_name = normalize_crate_name(dependency.get("package"))
        if package_name and package_name in package_index:
            return package_index[package_name]
        return workspace_aliases.get(alias_name)

    package_name = normalize_crate_name(dependency.get("package"))
    if package_name and package_name in package_index and dependency.get("path") is not None:
        return package_index[package_name]
    return None


def describe_rust_file(source_file: str | Path) -> RustFileContext:
    """Build resolution context for a Rust source file."""
    return _describe_rust_file_cached(
        str(source_file),
        get_project_root().resolve(),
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
    try:
        rel_to_manifest = source.relative_to(manifest_dir)
    except ValueError:
        rel_to_manifest = source.name
        rel_to_manifest = Path(rel_to_manifest)

    parts = rel_to_manifest.parts
    if rel_to_manifest == Path("build.rs"):
        return RustFileContext(
            source_file=source,
            manifest_dir=manifest_dir,
            package_name=package_name,
            crate_name=normalize_crate_name(package_name or manifest_dir.name),
            source_root=manifest_dir,
            root_files=(manifest_dir / "build.rs",),
            module_segments=(),
        )

    if parts[:2] == ("src", "bin") and len(parts) >= 3:
        bin_name = Path(parts[2]).stem
        bin_dir = manifest_dir / "src" / "bin" / bin_name
        root_files = (
            manifest_dir / "src" / "bin" / f"{bin_name}.rs",
            bin_dir / "main.rs",
        )
        if len(parts) == 3:
            module_segments: tuple[str, ...] = ()
        else:
            module_segments = _module_segments_from_rel(Path(*parts[3:]))
        return RustFileContext(
            source_file=source,
            manifest_dir=manifest_dir,
            package_name=package_name,
            crate_name=normalize_crate_name(bin_name),
            source_root=bin_dir,
            root_files=root_files,
            module_segments=module_segments,
        )

    if parts[:1] == ("src",):
        crate_name = package_name if rel_to_manifest == Path("src/main.rs") else library_crate_name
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

    if parts[:1] in {("tests",), ("examples",), ("benches",)} and len(parts) >= 2:
        root_name = Path(parts[1]).stem
        bucket = parts[0]
        root_dir = manifest_dir / bucket / root_name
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
            module_segments=() if len(parts) == 2 else _module_segments_from_rel(Path(*parts[2:])),
        )

    return RustFileContext(
        source_file=source,
        manifest_dir=manifest_dir,
        package_name=package_name,
        crate_name=package_name,
        source_root=source.parent,
        root_files=(source,),
        module_segments=(),
    )


def resolve_mod_declaration(
    module_name: str,
    source_file: str | Path,
    production_files: set[str],
    *,
    declared_path: str | None = None,
    production_index: RustProductionFileIndex | None = None,
) -> str | None:
    """Resolve `mod foo;` to `foo.rs` or `foo/mod.rs` relative to the file's module dir."""
    source = Path(resolve_path(str(source_file))).resolve()
    base_dir = (
        source.parent
        if source.name in {"lib.rs", "main.rs", "mod.rs", "build.rs"}
        else source.with_suffix("")
    )
    candidates: list[Path] = []
    if declared_path:
        candidates.append(source.parent / declared_path)
    candidates.extend((base_dir / f"{module_name}.rs", base_dir / module_name / "mod.rs"))
    for candidate in candidates:
        matched = _candidate_matches(
            candidate,
            production_files,
            production_index=production_index,
        )
        if matched:
            return matched
    return None


def resolve_include_file(
    include_path: str,
    source_file: str | Path,
    production_files: set[str],
    *,
    production_index: RustProductionFileIndex | None = None,
) -> str | None:
    """Resolve a literal ``include!("path.rs")`` relative to its owner."""
    source = Path(resolve_path(str(source_file))).resolve()
    return _candidate_matches(
        source.parent / include_path,
        production_files,
        production_index=production_index,
    )


def resolve_use_spec(
    spec: str,
    source_file: str | Path,
    production_files: set[str],
    package_index: dict[str, Path] | None = None,
    *,
    allow_crate_root_fallback: bool = True,
    production_index: RustProductionFileIndex | None = None,
) -> str | None:
    """Resolve a Rust `use` spec to a local module file when possible."""
    cleaned = _normalize_use_spec(spec)
    if not cleaned:
        return None

    package_index = package_index or build_workspace_package_index()
    context = describe_rust_file(source_file)
    dependency_aliases = build_local_dependency_alias_index(
        context.manifest_dir,
        package_index,
    )
    segments = [segment for segment in cleaned.split("::") if segment]
    if not segments:
        return None

    candidates: list[str | None] = []
    if cleaned.startswith("crate::"):
        candidates.append(
            _resolve_from_source_root(
                context.source_root,
                context.root_files,
                segments[1:],
                production_files,
                production_index=production_index,
                allow_root_fallback=allow_crate_root_fallback,
            )
        )
    elif segments[0] in {"self", "super"}:
        resolved_segments = _resolve_relative_segments(context.module_segments, segments)
        candidates.append(
            _resolve_from_source_root(
                context.source_root,
                context.root_files,
                resolved_segments,
                production_files,
                production_index=production_index,
                allow_root_fallback=allow_crate_root_fallback,
            )
        )
    else:
        first = normalize_crate_name(segments[0]) or segments[0]
        manifest_dir = dependency_aliases.get(first) or package_index.get(first)
        if manifest_dir is not None:
            lib_root = manifest_dir / "src"
            candidates.append(
                _resolve_from_source_root(
                    lib_root,
                    (manifest_dir / "src" / "lib.rs", manifest_dir / "src" / "main.rs"),
                    segments[1:],
                    production_files,
                    production_index=production_index,
                    allow_root_fallback=allow_crate_root_fallback,
                )
            )
        candidates.append(
            _resolve_from_source_root(
                context.source_root,
                context.root_files,
                list(context.module_segments) + segments,
                production_files,
                production_index=production_index,
                allow_root_fallback=False,
            )
        )
        candidates.append(
            _resolve_from_source_root(
                context.source_root,
                context.root_files,
                segments,
                production_files,
                production_index=production_index,
                allow_root_fallback=allow_crate_root_fallback,
            )
        )

    for resolved in candidates:
        if resolved:
            return resolved
    return None


def resolve_barrel_targets(
    filepath: str | Path,
    production_files: set[str],
    package_index: dict[str, Path] | None = None,
    production_index: RustProductionFileIndex | None = None,
    *,
    read_text_fn: Callable[[str], str | None] | None = None,
) -> set[str]:
    """Resolve `pub use` / `pub mod` targets from a Rust facade file."""
    try:
        if read_text_fn is not None:
            content = read_text_fn(resolve_path(str(filepath)))
            if content is None:
                return set()
        else:
            content = Path(resolve_path(str(filepath))).read_text(errors="replace")
    except OSError:
        return set()

    package_index = package_index or build_workspace_package_index()
    targets: set[str] = set()
    for spec in iter_pub_use_specs(content):
        resolved = resolve_use_spec(
            spec,
            filepath,
            production_files,
            package_index,
            allow_crate_root_fallback=False,
            production_index=production_index,
        )
        if resolved:
            targets.add(resolved)
    for module_name, declared_path in iter_mod_targets(content):
        resolved = resolve_mod_declaration(
            module_name,
            filepath,
            production_files,
            declared_path=declared_path,
            production_index=production_index,
        )
        if resolved:
            targets.add(resolved)
    return targets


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


def _resolve_relative_segments(
    module_segments: tuple[str, ...],
    segments: list[str],
) -> list[str]:
    resolved = list(module_segments)
    remaining = list(segments)
    while remaining and remaining[0] in {"self", "super"}:
        head = remaining.pop(0)
        if head == "super" and resolved:
            resolved.pop()
    resolved.extend(remaining)
    return resolved


def _resolve_from_source_root(
    source_root: Path,
    root_files: tuple[Path, ...],
    segments: list[str],
    production_files: set[str],
    *,
    production_index: RustProductionFileIndex | None,
    allow_root_fallback: bool,
) -> str | None:
    if not segments:
        return _match_root_files(
            root_files,
            production_files,
            production_index=production_index,
        )

    for width in range(len(segments), 0, -1):
        module_parts = segments[:width]
        if not module_parts:
            continue
        file_candidate = source_root.joinpath(*module_parts).with_suffix(".rs")
        mod_candidate = source_root.joinpath(*module_parts, "mod.rs")
        for candidate in (file_candidate, mod_candidate):
            matched = _candidate_matches(
                candidate,
                production_files,
                production_index=production_index,
            )
            if matched:
                return matched

    if allow_root_fallback:
        return _match_root_files(
            root_files,
            production_files,
            production_index=production_index,
        )
    return None


def _match_root_files(
    root_files: tuple[Path, ...],
    production_files: set[str],
    *,
    production_index: RustProductionFileIndex | None,
) -> str | None:
    for root_file in root_files:
        matched = _candidate_matches(
            root_file,
            production_files,
            production_index=production_index,
        )
        if matched:
            return matched
    return None


def _candidate_matches(
    candidate: Path,
    production_files: set[str],
    *,
    production_index: RustProductionFileIndex | None = None,
) -> str | None:
    index = production_index or build_production_file_index(production_files)
    lexical_candidate = candidate if candidate.is_absolute() else index.project_root / candidate
    candidate_abs = str(lexical_candidate.absolute())
    absolute_match = index.by_lexical_absolute.get(candidate_abs)
    if absolute_match is None:
        absolute_match = index.by_absolute.get(candidate_abs)
    if absolute_match is not None:
        return absolute_match
    return None


def match_production_candidate(
    candidate: Path,
    production_files: set[str],
    *,
    production_index: RustProductionFileIndex | None = None,
) -> str | None:
    """Public wrapper for matching a resolved candidate to the production-file set."""
    return _candidate_matches(
        candidate,
        production_files,
        production_index=production_index,
    )
