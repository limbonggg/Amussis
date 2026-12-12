"""Rust dependency graph builder."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from amussis.engine.detectors.graph import finalize_graph
from amussis.languages.rust._source_cache import read_rust_stripped_lines
from amussis.languages.rust.support import (
    build_local_dependency_alias_index,
    build_production_file_index,
    build_workspace_package_index,
    describe_rust_file,
    find_rust_files,
    iter_include_files,
    iter_mod_targets,
    iter_use_specs,
    mask_rust_string_literals_preserve_lines,
    resolve_mod_declaration,
    resolve_include_file,
    resolve_use_spec,
    strip_rust_comments,
)


def build_dep_graph(
    path: Path,
    *,
    include_mod_declarations: bool = True,
) -> dict[str, dict[str, Any]]:
    """Build a Rust dependency graph from `mod` and `use` declarations.

    Per file: one cached read, one strip + one mask shared by all three
    iterators, one ``describe_rust_file`` context and one dependency-alias
    index reused for every `use` spec (PERF-P0-1/P0-2). Previously each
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
        stripped = read_rust_stripped_lines(filepath)
        if stripped is None:
            continue
        masked = mask_rust_string_literals_preserve_lines(stripped)
        context = describe_rust_file(filepath)
        aliases = alias_by_manifest.get(context.manifest_dir)
        if aliases is None:
            aliases = build_local_dependency_alias_index(
                context.manifest_dir, package_index
            )
            alias_by_manifest[context.manifest_dir] = aliases

        if include_mod_declarations:
            for module_name, declared_path in iter_mod_targets(
                stripped, stripped=strip_rust_comments(stripped)
            ):
                resolved = resolve_mod_declaration(
                    module_name,
                    filepath,
                    file_set,
                    declared_path=declared_path,
                    production_index=production_index,
                )
                if resolved and resolved != filepath:
                    graph[filepath]["imports"].add(resolved)
                    graph[resolved]["importers"].add(filepath)

        for include_path in iter_include_files(stripped, stripped=stripped):
            resolved = resolve_include_file(
                include_path,
                filepath,
                file_set,
                production_index=production_index,
            )
            if resolved and resolved != filepath:
                graph[filepath]["imports"].add(resolved)
                graph[resolved]["importers"].add(filepath)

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
            if resolved and resolved != filepath:
                graph[filepath]["imports"].add(resolved)
                graph[resolved]["importers"].add(filepath)

    return finalize_graph(graph)


__all__ = ["build_dep_graph"]
