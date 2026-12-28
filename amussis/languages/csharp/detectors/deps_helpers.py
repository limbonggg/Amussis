"""Internal helpers for the C# static dependency graph builder."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from amussis.base.discovery.file_paths import resolve_path
from amussis.engine.detectors.graph import finalize_graph
from amussis.languages.csharp.detectors.deps_support_metadata import (
    expand_namespace_matches,
    parse_file_metadata,
    parse_file_symbols,
)
from amussis.languages.csharp.detectors.deps_support_projects import (
    find_csproj_files,
    map_file_to_project,
    parse_csproj_references,
    parse_project_assets_references,
)
from amussis.languages.csharp.detectors.deps_support_razor import (
    RazorView,
    build_component_index,
    build_extension_method_index,
    build_type_index,
    build_view_index,
    code_behind_for,
    collect_ambient_usings,
    find_razor_files,
    inherited_usings,
    normalize_view_ref,
    parse_razor_metadata,
)
from amussis.languages.csharp.extractors import (
    CSHARP_FILE_EXCLUSIONS,
    find_csharp_files,
)


def _link_view_edge(graph: dict[str, dict], source: str, target_path: str) -> None:
    target = resolve_path(target_path)
    if target == source:
        return
    graph[source]["imports"].add(target)
    graph[target]["importers"].add(source)


def _view_target_in_scope(
    target: str,
    file_to_namespace: dict[str, str | None],
    in_scope: set[str],
) -> bool:
    target_ns = file_to_namespace.get(target)
    return not (target_ns and in_scope and target_ns not in in_scope)


def _link_view_by_name(
    graph: dict[str, dict],
    source: str,
    names: set[str],
    index: dict[str, set[str]],
    in_scope: set[str],
    file_to_namespace: dict[str, str | None],
) -> None:
    for name in names:
        for target in index.get(name, ()):
            if _view_target_in_scope(target, file_to_namespace, in_scope):
                _link_view_edge(graph, source, target)


def _link_view_matches(
    source: str,
    view: RazorView,
    graph: dict[str, dict],
    view_index: dict[str, str],
) -> None:
    for view_ref in view.view_refs:
        referenced = view_index.get(normalize_view_ref(view_ref))
        if referenced:
            _link_view_edge(graph, source, referenced)


def _link_view_components(
    source: str,
    view: RazorView,
    graph: dict[str, dict],
    component_index: dict[str, str],
) -> None:
    for component_name in view.component_refs:
        defining_view = component_index.get(component_name)
        if defining_view:
            _link_view_edge(graph, source, defining_view)


def _link_view_file(
    filepath: str,
    *,
    graph: dict[str, dict],
    ambient: dict[str, set[str]],
    component_index: dict[str, str],
    view_index: dict[str, str],
    type_index: dict[str, set[str]],
    extension_index: dict[str, set[str]],
    file_to_namespace: dict[str, str | None],
    entrypoint_files: set[str],
) -> None:
    source = resolve_path(filepath)
    graph[source]
    view = parse_razor_metadata(filepath)
    in_scope = view.usings | inherited_usings(filepath, ambient)
    if view.namespace:
        in_scope.add(view.namespace)

    _link_view_by_name(
        graph, source, view.identifiers, type_index, in_scope, file_to_namespace
    )
    _link_view_by_name(
        graph,
        source,
        view.invoked_members,
        extension_index,
        in_scope,
        file_to_namespace,
    )
    _link_view_by_name(
        graph, source, view.convention_types, type_index, set(), file_to_namespace
    )

    _link_view_matches(source, view, graph, view_index)

    code_behind = code_behind_for(filepath)
    if code_behind:
        _link_view_edge(graph, source, code_behind)

    _link_view_components(source, view, graph, component_index)

    if view.is_routable:
        entrypoint_files.add(source)


def link_razor_views(
    path: Path,
    *,
    graph: dict[str, dict],
    cs_files: list[str],
    razor_files: list[str],
    file_to_namespace: dict[str, str | None],
    projects: list[Path],
    file_to_project: dict[str, Path],
    entrypoint_files: set[str],
) -> None:
    """Add graph edges contributed by Razor/Blazor views.

    Views are not scored as C# source, but they reference C# that nothing else
    references. Without these edges a code-behind partial or a component used
    only from markup looks orphaned.

    Edges resolve by type name rather than by whole namespace. A view's
    ``@using`` says which namespaces are in scope, not which files it depends
    on, so linking the whole namespace would mark every file in it as live and
    hide genuinely dead code.
    """
    if not razor_files:
        return

    file_to_project.update(map_file_to_project(razor_files, projects))
    ambient = collect_ambient_usings(razor_files)
    component_index = build_component_index(razor_files)
    view_index = build_view_index(razor_files)
    type_index = build_type_index(cs_files)
    extension_index = build_extension_method_index(cs_files)

    for filepath in razor_files:
        _link_view_file(
            filepath,
            graph=graph,
            ambient=ambient,
            component_index=component_index,
            view_index=view_index,
            type_index=type_index,
            extension_index=extension_index,
            file_to_namespace=file_to_namespace,
            entrypoint_files=entrypoint_files,
        )


@dataclass
class _StaticGraphIndex:
    """Source metadata and symbol indexes collected for the static graph."""

    namespace_to_files: dict[str, set[str]] = field(
        default_factory=lambda: defaultdict(set)
    )
    file_to_namespace: dict[str, str | None] = field(default_factory=dict)
    file_to_usings: dict[str, set[str]] = field(default_factory=dict)
    namespace_types: dict[tuple[str | None, str], set[str]] = field(
        default_factory=lambda: defaultdict(set)
    )
    namespace_symbols: dict[tuple[str | None, str], set[str]] = field(
        default_factory=lambda: defaultdict(set)
    )
    file_to_reference_symbols: dict[str, set[str]] = field(default_factory=dict)
    file_to_identifiers: dict[str, set[str]] = field(default_factory=dict)
    entrypoint_files: set[str] = field(default_factory=set)


def _collect_project_metadata(
    projects: list[Path],
) -> tuple[dict[Path, set[Path]], dict[Path, str | None]]:
    """Parse project references and root namespaces for every csproj."""
    project_refs: dict[Path, set[Path]] = {}
    project_root_ns: dict[Path, str | None] = {}
    for project in projects:
        refs, root_ns = parse_csproj_references(project)
        project_refs[project] = refs | parse_project_assets_references(project)
        project_root_ns[project] = root_ns
    return project_refs, project_root_ns


def _index_csharp_sources(
    cs_files: list[str],
    graph: dict[str, dict],
    index: _StaticGraphIndex,
) -> None:
    """Parse C# source metadata and populate the symbol indexes."""
    for filepath in cs_files:
        source = resolve_path(filepath)
        namespace, usings, is_entrypoint = parse_file_metadata(filepath)
        declared_types, identifiers, extension_methods = parse_file_symbols(filepath)
        index.file_to_namespace[source] = namespace
        index.file_to_usings[source] = usings
        index.file_to_identifiers[source] = identifiers
        for type_name in declared_types:
            index.namespace_types[namespace, type_name].add(source)
        reference_symbols = declared_types | extension_methods
        reference_symbols.update(
            name.removesuffix("Attribute")
            for name in declared_types
            if name.endswith("Attribute")
        )
        index.file_to_reference_symbols[source] = reference_symbols
        for symbol in reference_symbols:
            index.namespace_symbols[namespace, symbol].add(source)
        graph[source]
        if namespace:
            index.namespace_to_files[namespace].add(source)
        if is_entrypoint:
            index.entrypoint_files.add(source)


def _add_project_root_namespaces(
    index: _StaticGraphIndex,
    file_to_project: dict[str, Path],
    project_root_ns: dict[Path, str | None],
) -> None:
    """Alias files in a project into its declared RootNamespace."""
    for source, project in file_to_project.items():
        ns = project_root_ns.get(project)
        if ns and source not in index.namespace_to_files[ns]:
            index.namespace_to_files[ns].add(source)


def _project_to_namespaces(
    index: _StaticGraphIndex,
    file_to_project: dict[str, Path],
) -> dict[Path, set[str]]:
    """Group source namespaces by their owning project."""
    project_to_namespaces: dict[Path, set[str]] = defaultdict(set)
    for source, ns in index.file_to_namespace.items():
        if not ns:
            continue
        project = file_to_project.get(source)
        if project is not None:
            project_to_namespaces[project].add(ns)
    return project_to_namespaces


def _allowed_projects_for(
    source: str,
    file_to_project: dict[str, Path],
    project_refs: dict[Path, set[Path]],
) -> set[Path] | None:
    """Projects a file may reference: its own plus its project references."""
    project = file_to_project.get(source)
    if project is None:
        return None
    return {project} | project_refs.get(project, set())


def _allowed_namespaces_for(
    source: str,
    file_to_project: dict[str, Path],
    project_refs: dict[Path, set[Path]],
    project_to_namespaces: dict[Path, set[str]],
) -> set[str] | None:
    """Namespaces a file may reference, limited to its project's references."""
    allowed_projects = _allowed_projects_for(source, file_to_project, project_refs)
    if allowed_projects is None:
        return None
    allowed: set[str] = set()
    for allowed_project in allowed_projects:
        allowed.update(project_to_namespaces.get(allowed_project, set()))
    return allowed


def _project_allows(
    target: str,
    file_to_project: dict[str, Path],
    allowed_projects: set[Path] | None,
) -> bool:
    """Whether target belongs to an allowed project (or no project scope)."""
    return allowed_projects is None or file_to_project.get(target) in allowed_projects


def _namespace_allows(
    target: str,
    index: _StaticGraphIndex,
    allowed_namespaces: set[str] | None,
) -> bool:
    """Whether target's namespace is within the source's allowed set."""
    target_ns = index.file_to_namespace.get(target)
    return not (
        allowed_namespaces is not None
        and target_ns
        and target_ns not in allowed_namespaces
    )


def _link_identifier_symbols(
    source: str,
    namespace: str | None,
    index: _StaticGraphIndex,
    graph: dict[str, dict],
    allowed_projects: set[Path] | None,
    file_to_project: dict[str, Path],
) -> None:
    """Link a file to same-namespace files declaring identifiers it mentions."""
    for identifier in index.file_to_identifiers.get(source, set()):
        for target in index.namespace_symbols.get((namespace, identifier), set()):
            if target == source:
                continue
            if not _project_allows(target, file_to_project, allowed_projects):
                continue
            graph[source]["imports"].add(target)
            graph[target]["importers"].add(source)


def _using_target_allowed(
    target: str,
    *,
    type_targets: set[str] | None,
    source_identifiers: set[str],
    index: _StaticGraphIndex,
    allowed_projects: set[Path] | None,
    allowed_namespaces: set[str] | None,
    file_to_project: dict[str, Path],
) -> bool:
    if not _project_allows(target, file_to_project, allowed_projects):
        return False
    if not type_targets and not (
        index.file_to_reference_symbols.get(target, set()) & source_identifiers
    ):
        return False
    return _namespace_allows(target, index, allowed_namespaces)


def _link_using_targets(
    source: str,
    using_ns: str,
    index: _StaticGraphIndex,
    graph: dict[str, dict],
    allowed_projects: set[Path] | None,
    allowed_namespaces: set[str] | None,
    file_to_project: dict[str, Path],
) -> None:
    """Add edges from one file's using directive to its resolved targets."""
    type_namespace, _, type_name = using_ns.rpartition(".")
    type_targets = index.namespace_types.get((type_namespace or None, type_name))
    targets = type_targets or expand_namespace_matches(
        using_ns, index.namespace_to_files
    )
    source_identifiers = index.file_to_identifiers.get(source, set())
    for target in targets:
        if target == source:
            continue
        if not _using_target_allowed(
            target,
            type_targets=type_targets,
            source_identifiers=source_identifiers,
            index=index,
            allowed_projects=allowed_projects,
            allowed_namespaces=allowed_namespaces,
            file_to_project=file_to_project,
        ):
            continue
        graph[source]["imports"].add(target)
        graph[target]["importers"].add(source)


def _link_source_usings(
    source: str,
    usings: set[str],
    index: _StaticGraphIndex,
    graph: dict[str, dict],
    project_refs: dict[Path, set[Path]],
    project_to_namespaces: dict[Path, set[str]],
    file_to_project: dict[str, Path],
) -> None:
    """Add all identifier and using edges for one source file."""
    allowed_projects = _allowed_projects_for(source, file_to_project, project_refs)
    allowed_namespaces = _allowed_namespaces_for(
        source, file_to_project, project_refs, project_to_namespaces
    )
    namespace = index.file_to_namespace.get(source)
    _link_identifier_symbols(
        source,
        namespace,
        index,
        graph,
        allowed_projects,
        file_to_project,
    )
    for using_ns in usings:
        _link_using_targets(
            source,
            using_ns,
            index,
            graph,
            allowed_projects,
            allowed_namespaces,
            file_to_project,
        )


def build_static_dep_graph(path: Path) -> dict[str, dict]:
    """Build the heuristic graph from C# sources, Razor views and projects."""
    graph: dict[str, dict] = defaultdict(
        lambda: {"imports": set(), "importers": set()}
    )

    cs_files = find_csharp_files(path)
    razor_files = find_razor_files(path, tuple(CSHARP_FILE_EXCLUSIONS))
    if not cs_files and not razor_files:
        return finalize_graph({})

    projects = find_csproj_files(path)
    project_refs, project_root_ns = _collect_project_metadata(projects)
    file_to_project = map_file_to_project(cs_files, projects)

    index = _StaticGraphIndex()
    _index_csharp_sources(cs_files, graph, index)
    _add_project_root_namespaces(index, file_to_project, project_root_ns)
    project_to_namespaces = _project_to_namespaces(index, file_to_project)

    for source, usings in index.file_to_usings.items():
        _link_source_usings(
            source,
            usings,
            index,
            graph,
            project_refs,
            project_to_namespaces,
            file_to_project,
        )

    link_razor_views(
        path,
        graph=graph,
        cs_files=cs_files,
        razor_files=razor_files,
        file_to_namespace=index.file_to_namespace,
        projects=projects,
        file_to_project=file_to_project,
        entrypoint_files=index.entrypoint_files,
    )

    for source in index.entrypoint_files:
        graph[source]["importers"].add("__entrypoint__")

    return finalize_graph(dict(graph))
