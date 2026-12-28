"""AST import-graph instrument for amussis.

Builds the module import graph with per-edge import scope, runs Tarjan, and
reports the cross-layer SCC plus the layer-violation matrix.

Usage:
    python arch_graph.py                 # full report
    python arch_graph.py --json          # machine-readable
    python arch_graph.py --scope module  # module-scope-only graph
    python arch_graph.py --drop A->B     # simulate removing an edge (repeatable)

Read-only. Never imports amussis: pure `ast` parsing, so it measures the
source graph rather than a particular runtime path.
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from collections import defaultdict
from collections.abc import Iterator
from pathlib import Path

from repo_root import repo_root
from source_scan import (
    absolute_base,
    iter_source_files as _iter_source_files,
    module_name as _module_name,
    parse_file,
)

REPO = repo_root(__file__)
PKG = REPO / "amussis"
EXCLUDE_DIRS = {"tests", "data", "__pycache__", "node_modules"}

L0_BASE, L1_CONTRACTS, L2_FRAMEWORK, L3_PLUGIN, L4_ENGINE, L5_INTEL, L6_APP = range(7)
ROOT = 99

LAYER_NAMES = {
    L0_BASE: "L0 base",
    L1_CONTRACTS: "L1 contracts",
    L2_FRAMEWORK: "L2 languages/_framework",
    L3_PLUGIN: "L3 languages/<lang>",
    L4_ENGINE: "L4 engine",
    L5_INTEL: "L5 intelligence",
    L6_APP: "L6 app",
    ROOT: "root",
}

ENTRY_MODULES = frozenset({"amussis.cli", "amussis.__main__"})

ROOT_MODULES = {
    "amussis.state_io",
    "amussis.state_scoring",
    "amussis.state_score_snapshot",
    "amussis.state_ops",
    "amussis.state",
}

MAX_ROOT_EDGES = {
    "runtime": {
        "L0 base": 1,
        "L2 languages/_framework": 10,
        "L3 languages/<lang>": 13,
        "L4 engine": 7,
        "L5 intelligence": 16,
    },
}


def layer_of(module: str) -> int:
    if module in ENTRY_MODULES:
        return L6_APP
    if module in ROOT_MODULES:
        return ROOT
    parts = module.split(".")
    if len(parts) < 2 or parts[0] != "amussis":
        return ROOT
    top = parts[1]
    if top == "base":
        return L0_BASE
    if top == "app":
        return L6_APP
    if top == "intelligence":
        return L5_INTEL
    if top == "languages":
        if len(parts) < 3:
            return L2_FRAMEWORK
        if parts[2] == "_framework":
            return L2_FRAMEWORK
        return L3_PLUGIN
    if top == "engine":
        if len(parts) >= 3 and parts[2] in {"detectors", "contracts"}:
            return L1_CONTRACTS
        return L4_ENGINE
    return ROOT


def iter_source_files(root: Path) -> list[Path]:
    return _iter_source_files(
        root,
        exclude_dirs=frozenset(EXCLUDE_DIRS),
        tool_name="arch_graph",
        empty_refusal="refusing an empty graph",
    )


def module_name(path: Path) -> str:
    return _module_name(path, REPO)


class _Visitor(ast.NodeVisitor):
    def __init__(self, known: set[str], me: str, is_package: bool = False) -> None:
        self.known = known
        self.me = me
        self.is_package = is_package
        self.edges: list[tuple[str, str]] = []
        self._scope = "module"
        self._type_checking = False

    def visit_If(self, node: ast.If) -> None:
        if _is_type_checking(node.test):
            prev = self._type_checking
            self._type_checking = True
            for child in node.body:
                self.visit(child)
            self._type_checking = prev
            for child in node.orelse:
                self.visit(child)
            return
        self.generic_visit(node)

    def _visit_signature(self, node) -> None:
        """Annotations/decorators/defaults evaluate in the enclosing scope."""
        for child in node.decorator_list:
            self.visit(child)
        for d in [*node.args.defaults, *node.args.kw_defaults]:
            if d is not None:
                self.visit(d)
        for arg in [
            *node.args.posonlyargs,
            *node.args.args,
            *node.args.kwonlyargs,
        ]:
            if arg.annotation is not None:
                self.visit(arg.annotation)
        if node.args.vararg and node.args.vararg.annotation is not None:
            self.visit(node.args.vararg.annotation)
        if node.args.kwarg and node.args.kwarg.annotation is not None:
            self.visit(node.args.kwarg.annotation)
        if node.returns is not None:
            self.visit(node.returns)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._visit_signature(node)
        prev_scope = self._scope
        self._scope = "function"
        for child in node.body:
            self.visit(child)
        self._scope = prev_scope

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._visit_signature(node)  # type: ignore[arg-type]
        prev_scope = self._scope
        self._scope = "function"
        for child in node.body:
            self.visit(child)
        self._scope = prev_scope

    def _record(self, target: str | None) -> None:
        if target is None or target not in self.known:
            return
        scope = "type_checking" if self._type_checking else self._scope
        self.edges.append((target, scope))

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            self._record(_resolve_absolute(alias.name, self.known))

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        base = self._absolute_base(node)
        if not base:
            return
        for alias in node.names:
            if alias.name == "*":
                self._record(_resolve_absolute(base, self.known))
                continue
            self._record(
                _resolve_absolute(f"{base}.{alias.name}", self.known)
                or _resolve_absolute(base, self.known)
            )

    def _absolute_base(self, node: ast.ImportFrom) -> str:
        return absolute_base(node, self.me, self.is_package)


def _is_type_checking(test: ast.AST) -> bool:
    if isinstance(test, ast.Name):
        return test.id == "TYPE_CHECKING"
    if isinstance(test, ast.Attribute):
        return test.attr == "TYPE_CHECKING"
    return False


def _resolve_absolute(dotted: str, known: set[str]) -> str | None:
    if not dotted.startswith("amussis"):
        return None
    parts = dotted.split(".")
    for end in range(len(parts), 0, -1):
        cand = ".".join(parts[:end])
        if cand in known:
            return cand
    return None


def build_graph(root: Path = PKG) -> tuple[dict[str, set[str]], dict[tuple[str, str], set[str]]]:
    """Return (all-scope adjacency, edge-scope map)."""
    files = iter_source_files(root)
    known = {module_name(p) for p in files}
    adjacency: dict[str, set[str]] = {m: set() for m in known}
    scopes: dict[tuple[str, str], set[str]] = defaultdict(set)
    for path in files:
        tree = parse_file(path)
        if tree is None:
            continue
        me = module_name(path)
        visitor = _Visitor(known, me, is_package=path.name == "__init__.py")
        visitor.visit(tree)
        for target, scope in visitor.edges:
            if target == me:
                continue
            adjacency[me].add(target)
            scopes[(me, target)].add(scope)
    return adjacency, scopes


def _discover_node(
    node: str,
    adjacency: dict[str, set[str]],
    index: dict[str, int],
    low: dict[str, int],
    on_stack: dict[str, bool],
    stack: list[str],
    work: list[tuple[str, Iterator[str]]],
    counter: list[int],
) -> None:
    index[node] = low[node] = counter[0]
    counter[0] += 1
    stack.append(node)
    on_stack[node] = True
    work.append((node, iter(sorted(adjacency.get(node, ())))))


def _advance_child(
    node: str,
    child: str,
    adjacency: dict[str, set[str]],
    index: dict[str, int],
    low: dict[str, int],
    on_stack: dict[str, bool],
    stack: list[str],
    work: list[tuple[str, Iterator[str]]],
    counter: list[int],
) -> bool:
    """Process one child edge; return True when a new child was pushed."""
    if child not in adjacency:
        return False
    if child not in index:
        _discover_node(
            child, adjacency, index, low, on_stack, stack, work, counter
        )
        return True
    if on_stack.get(child):
        low[node] = min(low[node], index[child])
    return False


def _descend_or_finish(
    node: str,
    children: Iterator[str],
    adjacency: dict[str, set[str]],
    index: dict[str, int],
    low: dict[str, int],
    on_stack: dict[str, bool],
    stack: list[str],
    work: list[tuple[str, Iterator[str]]],
    counter: list[int],
) -> bool:
    for child in children:
        if _advance_child(
            node, child, adjacency, index, low, on_stack, stack, work, counter
        ):
            return True
    return False


def _pop_scc(
    node: str, stack: list[str], on_stack: dict[str, bool]
) -> list[str]:
    comp: list[str] = []
    while True:
        w = stack.pop()
        on_stack[w] = False
        comp.append(w)
        if w == node:
            break
    return comp


def tarjan(adjacency: dict[str, set[str]]) -> list[list[str]]:
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: dict[str, bool] = {}
    stack: list[str] = []
    sccs: list[list[str]] = []
    counter = [0]

    for start in adjacency:
        if start in index:
            continue
        work: list[tuple[str, Iterator[str]]] = []
        _discover_node(
            start, adjacency, index, low, on_stack, stack, work, counter
        )
        while work:
            node, children = work[-1]
            if _descend_or_finish(
                node, children, adjacency, index, low, on_stack, stack, work, counter
            ):
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == index[node]:
                sccs.append(_pop_scc(node, stack, on_stack))
    return sccs


def cross_layer_sccs(sccs: list[list[str]]) -> list[list[str]]:
    out = []
    for comp in sccs:
        if len(comp) < 2:
            continue
        if len({layer_of(m) for m in comp}) > 1:
            out.append(sorted(comp))
    return sorted(out, key=len, reverse=True)


def layer_matrix(adjacency: dict[str, set[str]]) -> dict[tuple[str, str], int]:
    counts: dict[tuple[str, str], int] = defaultdict(int)
    for src, targets in adjacency.items():
        for dst in targets:
            a, b = layer_of(src), layer_of(dst)
            if a != b:
                counts[(LAYER_NAMES[a], LAYER_NAMES[b])] += 1
    return counts


def upward_violations(adjacency: dict[str, set[str]]) -> list[tuple[str, str, int, int]]:
    """Edges where the target layer is strictly higher (more outward) than source."""
    out = []
    for src, targets in adjacency.items():
        for dst in targets:
            a, b = layer_of(src), layer_of(dst)
            if a == b:
                continue
            if a == ROOT or b == ROOT:
                continue
            if b > a:
                out.append((src, dst, a, b))
    return sorted(out)


def root_edges(adjacency: dict[str, set[str]]) -> dict[str, list[tuple[str, str]]]:
    """Edges into an unplaced (ROOT) module, keyed by *source* layer.

    This is the blind spot F2 described.  ``upward_violations`` skips every edge
    with a ROOT endpoint, so a leaf module importing ``amussis.state_io`` — or
    a brand-new unclassified top-level module — was counted by nothing: measured
    at 6 of 6 leaf sources invisible.  One total budget would only move the
    blindness (a rise in L0 could be paid for by a fall in L6), so the count is
    keyed by source layer and each key holds its own budget.
    """
    out: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for src, targets in adjacency.items():
        for dst in targets:
            if layer_of(dst) != ROOT:
                continue
            out[LAYER_NAMES[layer_of(src)]].append((src, dst))
    return {name: sorted(edges) for name, edges in sorted(out.items())}


def report(adjacency: dict[str, set[str]], scopes: dict, *, scope_filter: str) -> dict:
    if scope_filter == "module":
        graph = {
            src: {dst for dst in targets if scopes.get((src, dst)) == {"module"}}
            for src, targets in adjacency.items()
        }
    elif scope_filter == "module+tc":
        graph = {
            src: {
                dst
                for dst in targets
                if scopes.get((src, dst), set()) <= {"module", "type_checking"}
            }
            for src, targets in adjacency.items()
        }
    elif scope_filter == "runtime":
        graph = {
            src: {dst for dst in targets if "type_checking" not in scopes.get((src, dst), set())}
            for src, targets in adjacency.items()
        }
    else:
        graph = {src: set(t) for src, t in adjacency.items()}

    sccs = tarjan(graph)
    multi = [c for c in sccs if len(c) > 1]
    cross = cross_layer_sccs(sccs)
    matrix = layer_matrix(graph)
    upward = upward_violations(graph)
    return {
        "modules": len(graph),
        "edges": sum(len(t) for t in graph.values()),
        "sccs_gt1": len(multi),
        "modules_in_cycles": sum(len(c) for c in multi),
        "largest_scc": max((len(c) for c in multi), default=1),
        "cross_layer_sccs": cross,
        "cross_layer_module_count": sum(len(c) for c in cross),
        "layer_matrix": {f"{a} -> {b}": n for (a, b), n in sorted(matrix.items())},
        "upward_violations": upward,
        "root_edges": {name: len(edges) for name, edges in root_edges(graph).items()},
        "root_edge_budgets": MAX_ROOT_EDGES.get(scope_filter, {}),
        "multi_sccs": sorted(multi, key=len, reverse=True),
    }


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--scope", default="all", choices=["all", "runtime", "module", "module+tc"]
    )
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--drop", action="append", default=[], metavar="SRC->DST")
    ap.add_argument("--show-sccs", action="store_true")
    return ap


def _apply_drops(adjacency: dict[str, set[str]], specs: list[str]) -> None:
    for spec in specs:
        src, _, dst = spec.partition("->")
        src, dst = src.strip(), dst.strip()
        if dst in adjacency.get(src, set()):
            adjacency[src].discard(dst)
        else:
            print(f"!! no edge {src} -> {dst}", file=sys.stderr)


def _print_cross_layer_sccs(data: dict) -> None:
    for comp in data["cross_layer_sccs"]:
        by_layer: dict[str, int] = defaultdict(int)
        for m in comp:
            by_layer[LAYER_NAMES[layer_of(m)]] += 1
        print(f"  SCC[{len(comp)}] {dict(sorted(by_layer.items()))}")


def _print_root_edges(data: dict, scope: str) -> None:
    if not data["root_edges"]:
        return
    budgets = data["root_edge_budgets"]
    scope_note = (
        f"budgets pinned for scope={next(iter(MAX_ROOT_EDGES))}"
        if budgets
        else f"no budgets pinned for scope={scope}"
    )
    print(f"\nedges into unplaced (ROOT) modules, by source layer ({scope_note}):")
    for name, n in data["root_edges"].items():
        status = f"budget {budgets[name]}" if name in budgets else "unbudgeted"
        print(f"  {name:28s} {n:5d}  ({status})")


def _print_sccs(data: dict) -> None:
    for comp in data["multi_sccs"]:
        print(f"\nSCC[{len(comp)}]")
        for m in comp:
            print(f"   {m}")


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)

    adjacency, scopes = build_graph()
    _apply_drops(adjacency, args.drop)

    data = report(adjacency, scopes, scope_filter=args.scope)
    if args.json:
        print(json.dumps(data, indent=2))
        return 0

    print(f"scope={args.scope}  modules={data['modules']}  edges={data['edges']}")
    print(
        f"SCCs>1={data['sccs_gt1']}  modules_in_cycles={data['modules_in_cycles']}  "
        f"largest={data['largest_scc']}"
    )
    print(
        f"cross-layer SCCs={len(data['cross_layer_sccs'])}  "
        f"modules={data['cross_layer_module_count']}"
    )
    _print_cross_layer_sccs(data)
    print("\nlayer matrix (upward edges highlighted by 'upward_violations'):")
    for key, n in data["layer_matrix"].items():
        print(f"  {key:58s} {n:5d}")
    print(f"\nupward violations: {len(data['upward_violations'])}")
    _print_root_edges(data, args.scope)
    if args.show_sccs:
        _print_sccs(data)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
