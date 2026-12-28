"""Kotlin graph edges from discovered package/declaration ownership.

Kotlin does not require package-shaped directories or one declaration per file.
Explicit imports resolve through the parsed index, including aliases and member
imports. Inferred star/same-package edges cover unique type/constructor references
only; this is not compiler type resolution (extensions, overloads and Gradle
source-set visibility are deliberately not guessed).
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from .cache import get_or_parse_tree
from .kotlin_syntax import KotlinFile, parse_kotlin_file


def _qualify(package: str, name: str) -> str:
    return f"{package}.{name}" if package else name


def _load_kotlin_declarations(
    file_list: list[str],
    parser: Any,
    declarations: dict[str, dict[str, bool]],
) -> dict[str, KotlinFile]:
    files: dict[str, KotlinFile] = {}
    for file in file_list:
        cached = get_or_parse_tree(file, parser, "kotlin")
        if cached is None:
            continue
        facts = files[file] = parse_kotlin_file(cached[1].root_node)
        for name, is_type in facts.declarations.items():
            declarations[_qualify(facts.package, name)][file] = is_type
    return files


def _unique_owner(
    declarations: dict[str, dict[str, bool]],
    name: str,
    *,
    types_only: bool = False,
) -> str | None:
    candidates = declarations.get(name, {})
    if len(candidates) != 1:
        return None
    file, is_type = next(iter(candidates.items()))
    return file if is_type or not types_only else None


def _import_owner(path: str, declarations: dict[str, dict[str, bool]]) -> str | None:
    owner = _unique_owner(declarations, path)
    prefix = path
    while owner is None and "." in prefix:
        prefix = prefix.rsplit(".", 1)[0]
        owner = _unique_owner(declarations, prefix, types_only=True)
    return owner


def _reference_owner(
    name: str,
    facts: KotlinFile,
    declarations: dict[str, dict[str, bool]],
) -> str | None:
    local = _qualify(facts.package, name)
    if local in declarations:
        return _unique_owner(declarations, local, types_only=True)
    owners = {
        _unique_owner(declarations, _qualify(star, name), types_only=True)
        for star in facts.stars
        if _qualify(star, name) in declarations
    }
    return next(iter(owners)) if len(owners) == 1 else None


def _add_import_edges(
    facts: KotlinFile,
    edges: set[str],
    declarations: dict[str, dict[str, bool]],
) -> None:
    for path, _alias in facts.imports:
        owner = _import_owner(path, declarations)
        if owner is not None:
            edges.add(owner)
    for name in facts.references - facts.shadowed:
        owner = _reference_owner(name, facts, declarations)
        if owner is not None:
            edges.add(owner)


def _connect_kotlin_graph(
    graph: dict[str, dict[str, Any]],
    files: dict[str, KotlinFile],
    declarations: dict[str, dict[str, bool]],
) -> None:
    for file, facts in files.items():
        edges = graph[file]["imports"]
        _add_import_edges(facts, edges, declarations)
        edges.discard(file)
        for imported in edges:
            graph[imported]["importers"].add(file)


def finalize_graph_counts(graph: dict[str, dict[str, Any]]) -> None:
    """Populate dependency-graph node counts from their edge sets."""
    for data in graph.values():
        data.update(
            import_count=len(data["imports"]),
            importer_count=len(data["importers"]),
        )


def build_kotlin_graph(file_list: list[str], parser) -> dict[str, dict[str, Any]]:
    declarations: dict[str, dict[str, bool]] = defaultdict(dict)
    graph: dict[str, dict[str, Any]] = {
        file: {"imports": set(), "importers": set()} for file in file_list
    }
    files = _load_kotlin_declarations(file_list, parser, declarations)
    _connect_kotlin_graph(graph, files, declarations)
    finalize_graph_counts(graph)
    return graph
