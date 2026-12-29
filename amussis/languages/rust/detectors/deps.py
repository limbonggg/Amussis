"""Rust dependency graph builder."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from amussis.engine.detectors.graph import finalize_graph
from amussis.languages.rust._source_cache import rust_text_views
from amussis.languages.rust.support import (
    RustFileContext,
    RustProductionFileIndex,
    build_local_dependency_alias_index,
    build_production_file_index,
    build_workspace_package_index,
    describe_rust_file,
    find_rust_files,
    iter_include_files,
    iter_mod_targets,
    iter_use_specs,
    resolve_mod_declaration,
    resolve_include_file,
    resolve_use_spec,
)


def _add_dependency_edge(
    graph: dict[str, dict[str, Any]], filepath: str, resolved: str | None
) -> None:
    if resolved and resolved != filepath:
        graph[filepath]["imports"].add(resolved)
        graph[resolved]["importers"].add(filepath)


def _dependency_aliases(
    manifest_dir: Path,
    package_index: dict[str, Path],
    alias_by_manifest: dict[Path, dict[str, Path]],
) -> dict[str, Path]:
    aliases = alias_by_manifest.get(manifest_dir)
    if aliases is None:
        aliases = build_local_dependency_alias_index(manifest_dir, package_index)
        alias_by_manifest[manifest_dir] = aliases
    return aliases


def _collect_mod_edges(
    graph: dict[str, dict[str, Any]],
    filepath: str,
    stripped: str,
    *,
    file_set: set[str],
    production_index: RustProductionFileIndex,
) -> None:
    for module_name, declared_path in iter_mod_targets(stripped, stripped=stripped):
        resolved = resolve_mod_declaration(
            module_name,
            filepath,
            file_set,
            declared_path=declared_path,
            production_index=production_index,
        )
        _add_dependency_edge(graph, filepath, resolved)


def _collect_include_edges(
    graph: dict[str, dict[str, Any]],
    filepath: str,
    stripped: str,
    *,
    file_set: set[str],
    production_index: RustProductionFileIndex,
) -> None:
    for include_path in iter_include_files(stripped, stripped=stripped):
        resolved = resolve_include_file(
            include_path,
            filepath,
            file_set,
            production_index=production_index,
        )
        _add_dependency_edge(graph, filepath, resolved)


def _collect_use_edges(
    graph: dict[str, dict[str, Any]],
    filepath: str,
    stripped: str,
    masked: str,
    *,
    file_set: set[str],
    package_index: dict[str, Path],
    production_index: RustProductionFileIndex,
    context: RustFileContext,
    aliases: dict[str, Path],
) -> None:
    for spec in iter_use_specs(stripped, stripped=stripped, masked=masked):
        resolved = resolve_use_spec(
            spec,
            filepath,
            file_set,
            package_index,
            allow_crate_root_fallback=False,
            production_index=production_index,
            context=context,
            dependency_aliases=aliases,
        )
        _add_dependency_edge(graph, filepath, resolved)


def build_dep_graph(
    path: Path,
    *,
    include_mod_declarations: bool = True,
) -> dict[str, dict[str, Any]]:
    """Build a Rust dependency graph from `mod` and `use` declarations.

    Per file: one cached read, one strip + one mask shared by all three
    iterators, one ``describe_rust_file`` context and one dependency-alias
    index reused for every `use` spec. Previously each
    iterator re-stripped the file and each spec rebuilt the alias-key tuple
    with a ``Path.resolve()`` per package.
    """
    files = find_rust_files(path)
    graph = {filepath: {"imports": set(), "importers": set()} for filepath in files}
    if not graph:
        return {}

    file_set = set(graph.keys())
    production_index = build_production_file_index(file_set)
    package_index = build_workspace_package_index(path)
    alias_by_manifest: dict[Path, dict[str, Path]] = {}
    for filepath in files:
        _raw, stripped, masked = rust_text_views(filepath)
        if stripped is None or masked is None:
            continue
        context = describe_rust_file(filepath)
        aliases = _dependency_aliases(
            context.manifest_dir, package_index, alias_by_manifest
        )

        if include_mod_declarations:
            _collect_mod_edges(
                graph,
                filepath,
                stripped,
                file_set=file_set,
                production_index=production_index,
            )
        _collect_include_edges(
            graph,
            filepath,
            stripped,
            file_set=file_set,
            production_index=production_index,
        )
        _collect_use_edges(
            graph,
            filepath,
            stripped,
            masked,
            file_set=file_set,
            package_index=package_index,
            production_index=production_index,
            context=context,
            aliases=aliases,
        )

    return finalize_graph(graph)


__all__ = ["build_dep_graph"]
