"""Language-agnostic dependency graph algorithms.

The graph structure is: {resolved_path: {"imports": set, "importers": set,
"import_count": int, "importer_count": int}}
Nodes may also carry a deferred_imports set (imports skipped by cycle detection
when skip_deferred=True) and is_entry_point=True when a language builder has
explicit build/runtime-root evidence.
Language-specific modules build the graph; this module provides shared algorithms.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from amussis.base.discovery.file_paths import (

    matches_exclusion,

    rel,

    resolve_path,

)

from amussis.base.discovery.source import get_exclusions
from amussis.base.discovery.paths import get_project_root


def _excluded_keys(
    graph: dict[str, dict[str, Any]], exclusions: Sequence[str]
) -> set[str]:
    excluded_keys: set[str] = set()
    for k in graph:
        try:
            rel_k = str(Path(k).relative_to(get_project_root()))
        except ValueError:
            rel_k = k
        if any(matches_exclusion(rel_k, ex) for ex in exclusions):
            excluded_keys.add(k)
    return excluded_keys


def _prune_excluded(
    graph: dict[str, dict[str, Any]], excluded_keys: set[str]
) -> None:
    for k in excluded_keys:
        del graph[k]
    for v in graph.values():
        v["imports"] = v["imports"] - excluded_keys
        v["importers"] = v["importers"] - excluded_keys
        if "deferred_imports" in v:
            v["deferred_imports"] = v["deferred_imports"] - excluded_keys


def finalize_graph(graph: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Add ``import_count`` and ``importer_count`` to each graph node.

    Also filters out nodes matching global --exclude patterns, and removes
    references to excluded files from ``imports``/``importers`` sets and from
    ``deferred_imports`` when present.
    """
    exclusions = get_exclusions()
    if exclusions:
        _prune_excluded(graph, _excluded_keys(graph, exclusions))
    for v in graph.values():
        v["import_count"] = len(v["imports"])
        v["importer_count"] = len(v["importers"])
    return graph


def _strong_component(
    start: str,
    scc_stack: list[str],
    on_stack: dict[str, bool],
) -> list[str]:
    component: list[str] = []
    while True:
        w = scc_stack.pop()
        on_stack[w] = False
        component.append(w)
        if w == start:
            break
    return component


class _TarjanWalk:
    """Iterative Tarjan SCC walk over an import graph."""

    def __init__(
        self, graph: dict[str, dict[str, Any]], skip_deferred: bool
    ) -> None:
        self.graph = graph
        self.skip_deferred = skip_deferred
        self.index_counter = 0
        self.scc_stack: list[str] = []
        self.lowlinks: dict[str, int] = {}
        self.index: dict[str, int] = {}
        self.on_stack: dict[str, bool] = {}
        self.sccs: list[list[str]] = []

    def _get_edges(self, v: str) -> list[str]:
        node = self.graph.get(v, {})
        imports = node.get("imports", set())
        if self.skip_deferred:
            imports = imports - node.get("deferred_imports", set())
        return sorted(w for w in imports if w in self.graph)

    def _enter(
        self, v: str, call_stack: list[tuple[str, list[str], int]]
    ) -> None:
        self.index[v] = self.lowlinks[v] = self.index_counter
        self.index_counter += 1
        self.scc_stack.append(v)
        self.on_stack[v] = True
        call_stack.append((v, self._get_edges(v), 0))

    def _finish(
        self, v: str, call_stack: list[tuple[str, list[str], int]]
    ) -> None:
        if self.lowlinks[v] == self.index[v]:
            component = _strong_component(v, self.scc_stack, self.on_stack)
            if len(component) > 1:
                component.sort()
                self.sccs.append(component)
        call_stack.pop()
        if call_stack:
            parent = call_stack[-1][0]
            self.lowlinks[parent] = min(self.lowlinks[parent], self.lowlinks[v])

    def _step(self, call_stack: list[tuple[str, list[str], int]]) -> None:
        v, edges, ei = call_stack[-1]
        if ei < len(edges):
            w = edges[ei]
            call_stack[-1] = (v, edges, ei + 1)
            if w not in self.index:
                self._enter(w, call_stack)
            elif self.on_stack.get(w, False):
                self.lowlinks[v] = min(self.lowlinks[v], self.index[w])
        else:
            self._finish(v, call_stack)

    def run(self) -> list[list[str]]:
        for root in self.graph:
            if root in self.index:
                continue
            call_stack: list[tuple[str, list[str], int]] = []
            self._enter(root, call_stack)
            while call_stack:
                self._step(call_stack)
        return self.sccs


def detect_cycles(
    graph: dict[str, dict[str, Any]], *, skip_deferred: bool = True
) -> tuple[list[dict[str, Any]], int]:
    """Find import cycles using Tarjan's strongly connected components (iterative).

    When skip_deferred=True (default), deferred imports (inside functions) are
    excluded from cycle detection — they can't cause circular import errors.

    Returns (entries, total_files). Each entry: {"files": [abs_paths], "length": int}

    Ordering contract (stable across runs and ``PYTHONHASHSEED`` values):

    * ``files`` within an entry is sorted ascending.
    * Entries are ordered by ``length`` descending, then by the sorted member
      path tuple ascending. Both components are functions of the cycle's
      contents only, so the order never depends on hash-seed-dependent set
      iteration or on graph insertion order.
    """
    sccs = _TarjanWalk(graph, skip_deferred).run()
    return [
        {"files": scc, "length": len(scc)}
        for scc in sorted(sccs, key=lambda scc: (-len(scc), scc))
    ], len(graph)


def get_coupling_score(
    filepath: str, graph: dict[str, dict[str, Any]]
) -> dict[str, Any]:
    """Get coupling metrics for a file."""
    resolved = resolve_path(filepath)
    entry = graph.get(
        resolved,
        {"imports": set(), "importers": set(), "import_count": 0, "importer_count": 0},
    )
    fan_in = entry["importer_count"]
    fan_out = entry["import_count"]
    instability = fan_out / (fan_in + fan_out) if (fan_in + fan_out) > 0 else 0
    return {
        "fan_in": fan_in,
        "fan_out": fan_out,
        "instability": round(instability, 2),
        "importers": [rel(p) for p in sorted(entry["importers"])],
        "imports": [rel(p) for p in sorted(entry["imports"])],
    }
