"""C# dependency graph builder + coupling display commands."""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess  # nosec B404
from collections import defaultdict
from pathlib import Path

from amussis.base.discovery.file_paths import resolve_path
from amussis.base.exec_resolution import UnsafeToolInvocationError
from amussis.base.process_runner import run_bounded
from amussis.base.tool_execution_policy import tool_execution_refusal
from amussis.engine.detectors.graph import finalize_graph
from amussis.languages.csharp.detectors.deps_support_metadata import (
    expand_namespace_matches as _expand_namespace_matches,
    parse_file_metadata as _parse_file_metadata,
    parse_file_symbols as _parse_file_symbols,
)
from amussis.languages.csharp.detectors.deps_support_projects import (
    find_csproj_files as _find_csproj_files,
    map_file_to_project as _map_file_to_project,
    parse_csproj_references as _parse_csproj_references,
    parse_project_assets_references as _parse_project_assets_references,
)
from amussis.languages.csharp.detectors.deps_support_razor import (
    build_component_index as _build_component_index,
    build_extension_method_index as _build_extension_method_index,
    build_type_index as _build_type_index,
    build_view_index as _build_view_index,
    code_behind_for as _code_behind_for,
    collect_ambient_usings as _collect_ambient_usings,
    find_razor_files as _find_razor_files,
    inherited_usings as _inherited_usings,
    normalize_view_ref as _normalize_view_ref,
    parse_razor_metadata as _parse_razor_metadata,
)
from amussis.languages.csharp.detectors.deps_support_render import (
    build_graph_from_edge_map as _build_graph_from_edge_map,
    render_cycles_for_graph as _render_cycles_for_graph,
    render_deps_for_graph as _render_deps_for_graph,
    safe_resolve_graph_path as _safe_resolve_graph_path,
)
from amussis.languages.csharp.extractors import (
    CSHARP_FILE_EXCLUSIONS,
    find_csharp_files,
)

logger = logging.getLogger(__name__)

# The Roslyn command is a configured CLI wrapper: its argv comes from the
# operator's ``roslyn_cmd`` template (env / --lang-opt), not a fixed
# built-in descriptor, so ``cli`` is the consent an untrusted scan needs.
ROSLYN_CAPABILITIES = ("cli",)
ROSLYN_ANALYSIS_FAILED_REASON = "roslyn_analysis_failed"
ROSLYN_EDGE_LIMIT_REASON = "roslyn_edge_limit"
ROSLYN_EDGE_LIMIT_PREFIX = "the Roslyn report exceeded the edge budget"
_ROSLYN_MAX_EDGES_ENV = "AMUSSIS_CSHARP_ROSLYN_MAX_EDGES"
_DEFAULT_ROSLYN_TIMEOUT_SECONDS = 20
_MIB_BYTES = 1 << 20
_DEFAULT_ROSLYN_MAX_OUTPUT_BYTES = 5 * _MIB_BYTES
_DEFAULT_ROSLYN_MAX_EDGES = 200000


def _resolve_env_int(name: str, default: int, *, min_value: int = 1) -> int:
    """Read an integer env var with lower-bound clamping."""
    raw_value = os.environ.get(name)
    if raw_value is None:
        return default
    try:
        parsed = int(raw_value)
    except (TypeError, ValueError):
        return default
    return max(min_value, parsed)


def _parse_roslyn_graph_payload(
    payload: dict,
) -> tuple[dict[str, dict] | None, str | None]:
    """Parse Roslyn JSON payload into the shared graph format."""
    edge_map: dict[str, set[str]] = defaultdict(set)
    max_edges = _resolve_env_int(_ROSLYN_MAX_EDGES_ENV, _DEFAULT_ROSLYN_MAX_EDGES)
    edge_limit = f"{ROSLYN_EDGE_LIMIT_PREFIX} ({_ROSLYN_MAX_EDGES_ENV}="
    edge_count = 0

    files = payload.get("files")
    if isinstance(files, list):
        for entry in files:
            if not isinstance(entry, dict):
                continue
            source = entry.get("file")
            if not isinstance(source, str) or not source.strip():
                continue
            source_resolved = _safe_resolve_graph_path(source)
            edge_map[source_resolved]
            imports = entry.get("imports", [])
            if not isinstance(imports, list):
                imports = []
            for target in imports:
                if not isinstance(target, str) or not target.strip():
                    continue
                edge_map[source_resolved].add(_safe_resolve_graph_path(target))
                edge_count += 1
                if edge_count > max_edges:
                    return None, f"{edge_limit}{max_edges})"
        return _build_graph_from_edge_map(edge_map), None

    edges = payload.get("edges")
    if isinstance(edges, list):
        for edge in edges:
            if not isinstance(edge, dict):
                continue
            source = edge.get("source") or edge.get("from")
            target = edge.get("target") or edge.get("to")
            if not isinstance(source, str) or not source.strip():
                continue
            if not isinstance(target, str) or not target.strip():
                continue
            edge_map[_safe_resolve_graph_path(source)].add(
                _safe_resolve_graph_path(target)
            )
            edge_count += 1
            if edge_count > max_edges:
                return None, f"{edge_limit}{max_edges})"
        return _build_graph_from_edge_map(edge_map), None

    return None, None


def _build_roslyn_command(roslyn_cmd: str, path: Path) -> list[str] | None:
    """Convert command template to argv safely without shell execution.

    ``{path}`` is substituted **quoted**, then split with the shared
    Windows-aware splitter.  Substituting it bare broke on any spaced path
    (``C:\\Users\\John Doe\\...`` split into three argv), and substituting it
    inside the template's own quotes left a literal ``"`` in the token.  Quoting
    at substitution covers both: the splitter removes the quotes and the space
    stays inside one token.
    """
    from amussis.languages.cxx.compile_commands import split_command

    quoted_path = str(path).replace('"', '\\"')
    try:
        if "{path}" in roslyn_cmd:
            expanded = roslyn_cmd.replace('"{path}"', f'"{quoted_path}"')
            expanded = expanded.replace("{path}", f'"{quoted_path}"')
            argv = split_command(expanded)
        else:
            argv = split_command(roslyn_cmd)
            argv.append(str(path))
    except ValueError:
        return None
    return argv or None


def _build_dep_graph_roslyn(
    path: Path, roslyn_cmd: str | None = None
) -> tuple[dict[str, dict] | None, str | None]:
    """Try the optional Roslyn-backed graph, returning (graph, failure reason).

    ``(None, None)`` means Roslyn was not configured, or its execution was
    refused -- the coupling phase records that refusal itself. ``(None,
    reason)`` means the configured analysis ran and failed, so the caller can
    record that the heuristic graph is a fallback, not the configured analysis.
    """
    resolved_roslyn_cmd = (roslyn_cmd or "").strip()
    if not resolved_roslyn_cmd:
        resolved_roslyn_cmd = os.environ.get("AMUSSIS_CSHARP_ROSLYN_CMD", "").strip()
    roslyn_cmd = resolved_roslyn_cmd
    if not roslyn_cmd:
        return None, None

    if tool_execution_refusal(ROSLYN_CAPABILITIES) is not None:
        return None, None
    cmd = _build_roslyn_command(roslyn_cmd, path)
    if not cmd:
        return None, "the configured Roslyn command could not be parsed into argv"
    timeout_seconds = _resolve_env_int(
        "AMUSSIS_CSHARP_ROSLYN_TIMEOUT_SECONDS",
        _DEFAULT_ROSLYN_TIMEOUT_SECONDS,
    )
    max_output_bytes = _resolve_env_int(
        "AMUSSIS_CSHARP_ROSLYN_MAX_OUTPUT_BYTES",
        _DEFAULT_ROSLYN_MAX_OUTPUT_BYTES,
    )
    try:
        # Bounded byte capture: the cap is enforced while draining, so
        # memory stays within the report budget instead of allocating
        # the whole stream and rejecting it afterwards. Shim wrapping
        # and env scrubbing happen inside the runner; ``scan_root`` is
        # the scanned tree, so Windows taskkill resolves outside it.
        proc = run_bounded(
            cmd,
            shell=False,
            check=False,
            text=False,
            timeout=timeout_seconds,
            max_output_bytes=max_output_bytes,
            scan_root=path,
        )
    except subprocess.TimeoutExpired as exc:
        effective = exc.timeout if exc.timeout is not None else timeout_seconds
        return None, f"the Roslyn command timed out after {effective:g}s"
    except (UnsafeToolInvocationError, OSError) as exc:
        return None, f"the Roslyn command could not run: {exc}"
    if proc.returncode != 0:
        return None, f"the Roslyn command exited with status {proc.returncode}"
    stdout_bytes = proc.stdout or b""
    # Truncation means the kept bytes are a prefix, not the report:
    # never parse it (a complete JSON document inside the budget
    # followed by excess bytes must not become a graph) — fall back
    # to the heuristic path exactly like an oversize report. The
    # length check remains for runners that return uncapped bytes.
    if getattr(proc, "output_truncated", False) or len(stdout_bytes) > max_output_bytes:
        return None, "the Roslyn report exceeded the output budget"
    payload_text = stdout_bytes.decode("utf-8", errors="replace").strip()
    if not payload_text:
        return None, "the Roslyn command produced no output"
    try:
        payload = json.loads(payload_text)
    except json.JSONDecodeError:
        return None, "the Roslyn report was not valid JSON"
    if not isinstance(payload, dict):
        return None, "the Roslyn report was not a JSON object"
    graph, failure = _parse_roslyn_graph_payload(payload)
    if graph is None:
        return None, failure or "the Roslyn report contained no usable dependency graph"
    return graph, None


def _link_razor_views(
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

    file_to_project.update(_map_file_to_project(razor_files, projects))
    ambient = _collect_ambient_usings(razor_files)
    component_index = _build_component_index(razor_files)
    view_index = _build_view_index(razor_files)
    type_index = _build_type_index(cs_files)
    extension_index = _build_extension_method_index(cs_files)

    def _link(source: str, target_path: str) -> None:
        """Record a view's dependency on one file."""
        target = resolve_path(target_path)
        if target == source:
            return
        graph[source]["imports"].add(target)
        graph[target]["importers"].add(source)

    def _link_by_name(
        source: str, names: set[str], index: dict[str, set[str]], in_scope: set[str]
    ) -> None:
        """Link a view to files declaring the named symbols, within scope."""
        for name in names:
            for target in index.get(name, ()):
                target_ns = file_to_namespace.get(target)
                if target_ns and in_scope and target_ns not in in_scope:
                    continue
                _link(source, target)

    for filepath in razor_files:
        source = resolve_path(filepath)
        graph[source]
        view = _parse_razor_metadata(filepath)
        in_scope = view.usings | _inherited_usings(filepath, ambient)
        if view.namespace:
            in_scope.add(view.namespace)

        _link_by_name(source, view.identifiers, type_index, in_scope)
        _link_by_name(source, view.invoked_members, extension_index, in_scope)
        _link_by_name(source, view.convention_types, type_index, set())

        for view_ref in view.view_refs:
            referenced = view_index.get(_normalize_view_ref(view_ref))
            if referenced:
                _link(source, referenced)

        code_behind = _code_behind_for(filepath)
        if code_behind:
            _link(source, code_behind)

        for component_name in view.component_refs:
            defining_view = component_index.get(component_name)
            if defining_view:
                _link(source, defining_view)

        if view.is_routable:
            entrypoint_files.add(source)


def _build_static_dep_graph(path: Path) -> dict[str, dict]:
    """Build the heuristic graph from C# sources, Razor views and projects."""
    graph: dict[str, dict] = defaultdict(lambda: {"imports": set(), "importers": set()})

    cs_files = find_csharp_files(path)
    razor_files = _find_razor_files(path, tuple(CSHARP_FILE_EXCLUSIONS))
    if not cs_files and not razor_files:
        return finalize_graph({})

    projects = _find_csproj_files(path)
    project_refs: dict[Path, set[Path]] = {}
    project_root_ns: dict[Path, str | None] = {}
    for p in projects:
        refs, root_ns = _parse_csproj_references(p)
        project_refs[p] = refs | _parse_project_assets_references(p)
        project_root_ns[p] = root_ns

    file_to_project = _map_file_to_project(cs_files, projects)

    namespace_to_files: dict[str, set[str]] = defaultdict(set)
    file_to_namespace: dict[str, str | None] = {}
    file_to_usings: dict[str, set[str]] = {}
    namespace_types: dict[tuple[str | None, str], set[str]] = defaultdict(set)
    namespace_symbols: dict[tuple[str | None, str], set[str]] = defaultdict(set)
    file_to_reference_symbols: dict[str, set[str]] = {}
    file_to_identifiers: dict[str, set[str]] = {}
    entrypoint_files: set[str] = set()
    for filepath in cs_files:
        source = resolve_path(filepath)
        namespace, usings, is_entrypoint = _parse_file_metadata(filepath)
        declared_types, identifiers, extension_methods = _parse_file_symbols(filepath)
        file_to_namespace[source] = namespace
        file_to_usings[source] = usings
        file_to_identifiers[source] = identifiers
        for type_name in declared_types:
            namespace_types[namespace, type_name].add(source)
        reference_symbols = declared_types | extension_methods
        reference_symbols.update(
            name.removesuffix("Attribute") for name in declared_types if name.endswith("Attribute")
        )
        file_to_reference_symbols[source] = reference_symbols
        for symbol in reference_symbols:
            namespace_symbols[namespace, symbol].add(source)
        graph[source]
        if namespace:
            namespace_to_files[namespace].add(source)
        if is_entrypoint:
            entrypoint_files.add(source)

    for source, proj in file_to_project.items():
        ns = project_root_ns.get(proj)
        if ns and source not in namespace_to_files[ns]:
            namespace_to_files[ns].add(source)

    project_to_namespaces: dict[Path, set[str]] = defaultdict(set)
    for source, ns in file_to_namespace.items():
        if not ns:
            continue
        proj = file_to_project.get(source)
        if proj is not None:
            project_to_namespaces[proj].add(ns)

    def _allowed_projects_for(source: str) -> set[Path] | None:
        """Projects a file may reference: its own plus its project references."""
        proj = file_to_project.get(source)
        if proj is None:
            return None
        return {proj} | project_refs.get(proj, set())

    def _allowed_namespaces_for(source: str) -> set[str] | None:
        """Namespaces a file may reference, limited to its project's references."""
        allowed_projects = _allowed_projects_for(source)
        if allowed_projects is None:
            return None
        allowed: set[str] = set()
        for ap in allowed_projects:
            allowed.update(project_to_namespaces.get(ap, set()))
        return allowed

    def _link_usings(source: str, usings: set[str]) -> None:
        """Add graph edges from one file to every file its usings resolve to."""
        allowed_projects = _allowed_projects_for(source)
        allowed_namespaces = _allowed_namespaces_for(source)

        namespace = file_to_namespace.get(source)
        for identifier in file_to_identifiers.get(source, set()):
            for target in namespace_symbols.get((namespace, identifier), set()):
                if target == source:
                    continue
                if (
                    allowed_projects is not None
                    and file_to_project.get(target) not in allowed_projects
                ):
                    continue
                graph[source]["imports"].add(target)
                graph[target]["importers"].add(source)

        for using_ns in usings:
            type_namespace, _, type_name = using_ns.rpartition(".")
            type_targets = namespace_types.get((type_namespace or None, type_name))
            targets = type_targets or _expand_namespace_matches(using_ns, namespace_to_files)
            for target in targets:
                if target == source:
                    continue
                if (
                    allowed_projects is not None
                    and file_to_project.get(target) not in allowed_projects
                ):
                    continue
                if not type_targets and not (
                    file_to_reference_symbols.get(target, set())
                    & file_to_identifiers.get(source, set())
                ):
                    continue
                target_ns = file_to_namespace.get(target)
                if (
                    allowed_namespaces is not None
                    and target_ns
                    and target_ns not in allowed_namespaces
                ):
                    continue
                graph[source]["imports"].add(target)
                graph[target]["importers"].add(source)

    for source, usings in file_to_usings.items():
        _link_usings(source, usings)

    _link_razor_views(
        path,
        graph=graph,
        cs_files=cs_files,
        razor_files=razor_files,
        file_to_namespace=file_to_namespace,
        projects=projects,
        file_to_project=file_to_project,
        entrypoint_files=entrypoint_files,
    )

    for source in entrypoint_files:
        graph[source]["importers"].add("__entrypoint__")

    return finalize_graph(dict(graph))


def build_dep_graph_with_status(
    path: Path, roslyn_cmd: str | None = None
) -> tuple[dict[str, dict], str | None]:
    """Build the C# graph, reporting why a configured Roslyn run fell back."""
    roslyn_graph, roslyn_failure = _build_dep_graph_roslyn(
        path, roslyn_cmd=roslyn_cmd
    )
    if roslyn_graph is not None:
        return roslyn_graph, None
    return _build_static_dep_graph(path), roslyn_failure


def build_dep_graph(path: Path, roslyn_cmd: str | None = None) -> dict[str, dict]:
    """Build a C# dependency graph compatible with shared graph detectors."""
    graph, failure = build_dep_graph_with_status(path, roslyn_cmd=roslyn_cmd)
    if failure is not None:
        logger.warning("C# Roslyn failed (%s); using static fallback", failure)
    return graph


def resolve_roslyn_cmd_from_args(args) -> str | None:
    """Resolve roslyn command from detector runtime options."""
    runtime_options = getattr(args, "lang_runtime_options", None)
    if isinstance(runtime_options, dict):
        runtime_value = runtime_options.get("roslyn_cmd", "")
        if isinstance(runtime_value, str) and runtime_value.strip():
            return runtime_value.strip()
    return None


def cmd_deps(args: argparse.Namespace) -> None:
    """Show dependency info for a specific C# file or top coupled files."""
    graph = build_dep_graph(Path(args.path), roslyn_cmd=resolve_roslyn_cmd_from_args(args))
    _render_deps_for_graph(args, graph=graph)


def cmd_cycles(args: argparse.Namespace) -> None:
    """Show import cycles in C# source files."""
    graph = build_dep_graph(Path(args.path), roslyn_cmd=resolve_roslyn_cmd_from_args(args))
    _render_cycles_for_graph(args, graph=graph)
