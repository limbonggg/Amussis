"""Dependency graph + coupling analysis (fan-in/fan-out) + dynamic imports."""

from __future__ import annotations

import json
import os
import re
from collections import defaultdict
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import Any

from amussis.base.discovery.file_paths import rel, resolve_path
from amussis.base.discovery.paths import get_project_root
from amussis.base.discovery.source import (
    find_source_files,
    find_ts_and_tsx_files,
    read_file_text,
)
from amussis.base.output.terminal import colorize, print_table
from amussis.base.search.grep import grep_files
from amussis.engine.detectors.graph import (
    detect_cycles,
    finalize_graph,
    get_coupling_score,
)
from amussis.languages.typescript.detectors.deps.resolve import (
    find_tsconfig_root as _find_tsconfig_root,
)
from amussis.languages.typescript.detectors.deps.resolve import (
    load_tsconfig_paths as _load_tsconfig_paths,
)
from amussis.languages.typescript.detectors.deps.resolve import (
    resolve_module as _resolve_module,
)
from amussis.languages.typescript.detectors.deps.runtime import (
    build_dynamic_import_targets as _build_dynamic_import_targets,
)
from amussis.languages.typescript.detectors.deps.runtime import (
    ts_alias_resolver as _ts_alias_resolver,
)
from amussis.languages._framework.frameworks.registry import (
    framework_source_extensions,
)


def _framework_extensions() -> tuple[str, ...]:
    """Framework source extensions for the node ecosystem, registry-driven.

    Resolved at call time so newly-registered specs (e.g. by tests via
    ``register_framework_spec``) are picked up without module reload.
    """
    return framework_source_extensions(ecosystem="node")


_IMPORT_HINT_RE = re.compile(r"""(?:\bfrom\s+['"]|\bimport\s+['"])""")
_IMPORT_SPEC_RE = re.compile(
    r"""(?:from\s+|import\s+)(?:type\s+)?['"]([^'"]+)['"]"""
)
_DENO_EXTERNAL_PREFIXES = ("http://", "https://", "npm:", "jsr:")


def _extract_module_specifiers(line: str) -> list[str]:
    """Extract static import/export module specifiers from one source line."""
    return [match.group(1) for match in _IMPORT_SPEC_RE.finditer(line)]


def _consume_block_comment_tail(rest: str) -> tuple[str, bool]:
    """Return text after one block-comment close, or mark the line consumed."""
    end = rest.find("*/")
    if end == -1:
        return "", True
    return rest[end + 2 :], False


def _strip_leading_comments(rest: str) -> tuple[str, bool]:
    """Strip leading block and line comments; report an unclosed block comment."""
    while True:
        stripped = rest.lstrip()
        if stripped.startswith("//"):
            return "", False
        if not stripped.startswith("/*"):
            return rest, False
        end = stripped.find("*/", 2)
        if end == -1:
            return "", True
        rest = stripped[end + 2 :]


def _code_lines(content: str) -> list[str]:
    """Return source lines with leading // and /* */ comments removed.

    Only comments that start a line (after whitespace) are recognised. A
    line can't start with a regex literal's `/*` or `//`, so this never
    mistakes a regex like `/[/*]/` for a comment and drops later imports.
    """
    lines: list[str] = []
    in_block = False
    for line in content.splitlines():
        rest = line
        if in_block:
            rest, in_block = _consume_block_comment_tail(rest)
            if in_block:
                continue
        rest, started_block = _strip_leading_comments(rest)
        if started_block:
            in_block = True
        if rest:
            lines.append(rest)
    return lines


def _grep_imports_outside_comments(files: list[str]) -> list[tuple[str, str]]:
    """Return (filepath, line) import hits, skipping commented-out lines.

    Usage examples in JSDoc blocks (`* import { x } from "./y"`) are not real
    edges and would otherwise create phantom import cycles.
    """
    project_root = get_project_root()
    hits: list[tuple[str, str]] = []
    for filepath in files:
        abs_path = (
            filepath if os.path.isabs(filepath) else str(project_root / filepath)
        )
        content = read_file_text(abs_path)
        if content is None:
            continue
        for line in _code_lines(content):
            if _IMPORT_HINT_RE.search(line):
                hits.append((filepath, line))
    return hits


def _record_import_edges(
    source_resolved: str,
    filepath: str,
    content: str,
    *,
    tsconfig_root: Path,
    tsconfig_paths: dict[str, str],
    graph: dict[str, dict[str, Any]],
    project_root: Path,
) -> None:
    graph[source_resolved]
    for module_path in _extract_module_specifiers(content):
        if module_path.startswith(_DENO_EXTERNAL_PREFIXES):
            graph[source_resolved]["external_imports"].add(module_path)
            continue
        _resolve_module(
            module_path,
            filepath,
            tsconfig_paths,
            tsconfig_root,
            graph,
            source_resolved,
            source_root=project_root,
        )


def _process_import_file(
    filepath: str,
    content: str,
    *,
    graph: dict[str, dict[str, Any]],
    config_for_directory: Callable[[Path], tuple[Path, dict[str, str]]],
    project_root: Path,
) -> None:
    source_resolved = resolve_path(filepath)
    tsconfig_root, tsconfig_paths = config_for_directory(Path(source_resolved).parent)
    _record_import_edges(
        source_resolved,
        filepath,
        content,
        tsconfig_root=tsconfig_root,
        tsconfig_paths=tsconfig_paths,
        graph=graph,
        project_root=project_root,
    )


def build_dep_graph(
    path: Path,
    roslyn_cmd: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Build a dependency graph: for each file, who it imports and who imports it.

    Returns {resolved_path: {"imports": set[str], "importers": set[str], "import_count": int, "importer_count": int}}
    """
    del roslyn_cmd
    graph: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"imports": set(), "importers": set(), "external_imports": set()}
    )
    project_root = get_project_root()

    @cache
    def config_for_directory(directory: Path) -> tuple[Path, dict[str, str]]:
        root = _find_tsconfig_root(directory, project_root)
        return root, _load_tsconfig_paths(root)

    ts_files = find_ts_and_tsx_files(path)
    hits = _grep_imports_outside_comments(ts_files)
    for filepath, content in hits:
        _process_import_file(
            filepath,
            content,
            graph=graph,
            config_for_directory=config_for_directory,
            project_root=project_root,
        )

    fw_files = find_source_files(path, list(_framework_extensions()))
    if fw_files:
        fw_hits = grep_files(_IMPORT_HINT_RE.pattern, fw_files)
        for filepath, _lineno, content in fw_hits:
            _process_import_file(
                filepath,
                content,
                graph=graph,
                config_for_directory=config_for_directory,
                project_root=project_root,
            )

    return finalize_graph(dict(graph))


def _emit_file_dependency_info(
    file_arg: str,
    graph: dict[str, dict[str, Any]],
    *,
    as_json: bool,
) -> None:
    coupling = get_coupling_score(file_arg, graph)
    if as_json:
        print(json.dumps({"file": rel(file_arg), **coupling}, indent=2))
        return
    print(colorize(f"\nDependency info: {rel(file_arg)}\n", "bold"))
    print(f"  Fan-in (importers):  {coupling['fan_in']}")
    print(f"  Fan-out (imports):   {coupling['fan_out']}")
    print(f"  Instability:         {coupling['instability']}")
    if coupling["importers"]:
        print(colorize(f"\n  Imported by ({coupling['fan_in']}):", "cyan"))
        for p in coupling["importers"][:20]:
            print(f"    {p}")
    if coupling["imports"]:
        print(colorize(f"\n  Imports ({coupling['fan_out']}):", "cyan"))
        for p in coupling["imports"][:20]:
            print(f"    {p}")


def _scored_coupled_files(graph: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    scored: list[dict[str, Any]] = []
    for filepath, entry in graph.items():
        total = entry["import_count"] + entry["importer_count"]
        if total > 5:
            scored.append(
                {
                    "file": filepath,
                    "fan_in": entry["importer_count"],
                    "fan_out": entry["import_count"],
                    "total": total,
                }
            )
    scored.sort(key=lambda x: -x["total"])
    return scored


def cmd_deps(args: Any) -> None:
    """Show dependency info for a specific file or top coupled files.

    ``--json`` emits the canonical detector payload ``{"count": N,
    "entries": [...]}``: one entry per file over the coupling threshold
    (``file``, ``fan_in``, ``fan_out``, ``total``), ``count`` being the
    number of entries in the payload. ``--top`` limits the rows shown in
    the human table; the JSON payload stays complete.
    """
    graph = build_dep_graph(Path(args.path))

    if hasattr(args, "file") and args.file:
        _emit_file_dependency_info(args.file, graph, as_json=bool(args.json))
        return

    scored = _scored_coupled_files(graph)
    if args.json:
        entries = [{**s, "file": rel(s["file"])} for s in scored]
        print(json.dumps({"count": len(scored), "entries": entries}, indent=2))
        return

    print(colorize(f"\nMost coupled files: {len(scored)} with >5 connections\n", "bold"))
    rows = [
        [rel(s["file"]), str(s["fan_in"]), str(s["fan_out"]), str(s["total"])]
        for s in scored[: args.top]
    ]
    print_table(["File", "In", "Out", "Total"], rows, [60, 5, 5, 6])


def cmd_cycles(args: Any) -> None:
    """Show import cycles in the codebase.

    ``--json`` emits the canonical detector payload ``{"count": N,
    "entries": [...]}`` -- one entry per cycle (``length``, ``files``) --
    with ``cycles`` kept as a legacy alias of ``entries`` so a consumer of
    the old key keeps working. ``--top`` limits the rows shown in the
    human output.
    """
    graph = build_dep_graph(Path(args.path))
    cycles, _ = detect_cycles(graph)

    if args.json:
        entries = [
            {"length": cy["length"], "files": [rel(f) for f in cy["files"]]}
            for cy in cycles
        ]
        print(
            json.dumps(
                {
                    "count": len(entries),
                    "entries": entries,
                    "cycles": entries,
                },
                indent=2,
            )
        )
        return

    if not cycles:
        print(colorize("\nNo import cycles found.", "green"))
        return

    print(colorize(f"\nImport cycles: {len(cycles)}\n", "bold"))
    for i, cy in enumerate(cycles[: args.top]):
        files = [rel(f) for f in cy["files"]]
        print(
            colorize(
                f"  Cycle {i + 1} ({cy['length']} files):",
                "red" if cy["length"] > 3 else "yellow",
            )
        )
        for f in files[:8]:
            print(f"    {f}")
        if len(files) > 8:
            print(f"    ... +{len(files) - 8} more")
        print()


def build_dynamic_import_targets(path: Path, extensions: list[str]) -> set[str]:
    """Find files referenced by dynamic imports (import('...')) and side-effect imports."""
    return _build_dynamic_import_targets(
        path,
        extensions,
        framework_extensions=_framework_extensions(),
        grep_files_fn=grep_files,
        find_source_files_fn=find_source_files,
    )


def ts_alias_resolver(target: str) -> str:
    """Resolve TS path aliases using tsconfig.json paths."""
    return _ts_alias_resolver(
        target,
        load_paths_fn=_load_tsconfig_paths,
        project_root=get_project_root(),
    )
