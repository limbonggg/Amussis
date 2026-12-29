"""Rust module-path resolution against the production-file index."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from amussis.base.discovery.file_paths import resolve_path
from amussis.languages.rust.support_manifest import normalize_crate_name
from amussis.languages.rust.support_modules import (
    RustProductionFileIndex,
    build_local_dependency_alias_index,
    build_production_file_index,
    build_workspace_package_index,
    describe_rust_file,
)
from amussis.languages.rust.support_text import (
    _normalize_use_spec,
    iter_mod_targets,
    iter_pub_use_specs,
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
        # An explicit #[path] names the exact file the compiler reads. When
        # it is absent from the production set (generated/excluded), return
        # None rather than crediting a conventional sibling — a different
        # file than the compiler would compile.
        matched = _candidate_matches(
            source.parent / declared_path,
            production_files,
            production_index=production_index,
        )
        return matched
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


def _build_use_context(
    source_file: str | Path,
    package_index: dict[str, Path] | None,
    context,
    dependency_aliases: dict[str, Path] | None,
):
    if not package_index:
        package_index = build_workspace_package_index()
    if context is None:
        context = describe_rust_file(source_file)
    if dependency_aliases is None:
        dependency_aliases = build_local_dependency_alias_index(
            context.manifest_dir,
            package_index,
        )
    return package_index, context, dependency_aliases


def _resolve_crate_spec(
    segments: list[str],
    context,
    production_files: set[str],
    *,
    production_index: RustProductionFileIndex | None,
    allow_crate_root_fallback: bool,
) -> str | None:
    return _resolve_from_source_root(
        context.source_root,
        context.root_files,
        segments[1:],
        production_files,
        production_index=production_index,
        allow_root_fallback=allow_crate_root_fallback,
    )


def _resolve_relative_spec(
    segments: list[str],
    context,
    production_files: set[str],
    *,
    production_index: RustProductionFileIndex | None,
    allow_crate_root_fallback: bool,
) -> str | None:
    resolved_segments = _resolve_relative_segments(context.module_segments, segments)
    return _resolve_from_source_root(
        context.source_root,
        context.root_files,
        resolved_segments,
        production_files,
        production_index=production_index,
        allow_root_fallback=allow_crate_root_fallback,
    )


def _external_spec_candidates(
    segments: list[str],
    context,
    production_files: set[str],
    package_index: dict[str, Path],
    dependency_aliases: dict[str, Path],
    *,
    production_index: RustProductionFileIndex | None,
    allow_crate_root_fallback: bool,
) -> list[str | None]:
    candidates: list[str | None] = []
    first = normalize_crate_name(segments[0]) or segments[0]
    manifest_dir = dependency_aliases.get(first) or package_index.get(first)
    if manifest_dir is not None:
        candidates.append(
            _resolve_from_source_root(
                manifest_dir / "src",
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
    return candidates


def resolve_use_spec(
    spec: str,
    source_file: str | Path,
    production_files: set[str],
    package_index: dict[str, Path] | None = None,
    *,
    allow_crate_root_fallback: bool = True,
    production_index: RustProductionFileIndex | None = None,
    context=None,
    dependency_aliases: dict[str, Path] | None = None,
) -> str | None:
    """Resolve a Rust `use` spec to a local module file when possible.

    ``context``/``dependency_aliases`` let dep-graph building compute each
    file's context + alias index once and pass it in, instead of rebuilding
    the sorted alias-key tuple (with a `Path.resolve()` per package) on
    every spec.
    """
    cleaned = _normalize_use_spec(spec)
    if not cleaned:
        return None

    package_index, context, dependency_aliases = _build_use_context(
        source_file, package_index, context, dependency_aliases
    )
    segments = [segment for segment in cleaned.split("::") if segment]
    if not segments:
        return None

    candidates: list[str | None] = []
    if cleaned.startswith("crate::"):
        candidates.append(
            _resolve_crate_spec(
                segments,
                context,
                production_files,
                production_index=production_index,
                allow_crate_root_fallback=allow_crate_root_fallback,
            )
        )
    elif segments[0] in {"self", "super"}:
        candidates.append(
            _resolve_relative_spec(
                segments,
                context,
                production_files,
                production_index=production_index,
                allow_crate_root_fallback=allow_crate_root_fallback,
            )
        )
    else:
        candidates.extend(
            _external_spec_candidates(
                segments,
                context,
                production_files,
                package_index,
                dependency_aliases,
                production_index=production_index,
                allow_crate_root_fallback=allow_crate_root_fallback,
            )
        )

    for resolved in candidates:
        if resolved:
            return resolved
    return None


def _read_barrel_content(
    filepath: str | Path,
    read_text_fn: Callable[[str], str | None] | None,
) -> str | None:
    try:
        resolved = resolve_path(str(filepath))
        if read_text_fn is not None:
            return read_text_fn(resolved)
        return Path(resolved).read_text(errors="replace")
    except OSError:
        return None


def _use_spec_targets(
    content: str,
    filepath: str | Path,
    production_files: set[str],
    package_index: dict[str, Path],
    production_index: RustProductionFileIndex | None,
) -> set[str]:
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
    return targets


def _mod_targets(
    content: str,
    filepath: str | Path,
    production_files: set[str],
    production_index: RustProductionFileIndex | None,
) -> set[str]:
    targets: set[str] = set()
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


def resolve_barrel_targets(
    filepath: str | Path,
    production_files: set[str],
    package_index: dict[str, Path] | None = None,
    production_index: RustProductionFileIndex | None = None,
    *,
    read_text_fn: Callable[[str], str | None] | None = None,
) -> set[str]:
    """Resolve `pub use` / `pub mod` targets from a Rust facade file."""
    content = _read_barrel_content(filepath, read_text_fn)
    if content is None:
        return set()

    package_index = package_index or build_workspace_package_index()
    targets = _use_spec_targets(
        content, filepath, production_files, package_index, production_index
    )
    targets |= _mod_targets(content, filepath, production_files, production_index)
    return targets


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
