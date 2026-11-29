"""AST import-graph instrument for amussis (PLAN-B §1.2 / §2 / §8).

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

REPO = repo_root(__file__)
PKG = REPO / "amussis"
EXCLUDE_DIRS = {"tests", "data", "__pycache__", "node_modules"}

# --------------------------------------------------------------------------
# Layer model v2 (PLAN-B §1.2)
# --------------------------------------------------------------------------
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

#: Modules that are the *top* of the graph rather than a layer.
#:
#: ``amussis.cli`` is the console script (``[project.scripts] amussis =
#: "amussis.cli:main"``) and ``amussis.__main__`` is ``python -m
#: amussis``.  Measured before the promotion: the only edge into either is
#: ``amussis.__main__ -> amussis.cli``, and both land in L6, so promoting
#: them adds zero upward violations — and it stops the ratchet treating the
#: entry point as an unclassified module.
ENTRY_MODULES = frozenset({"amussis.cli", "amussis.__main__"})

#: Modules that exist but are not placed in the layer model: the 1.x state
#: compat shims.
#:
#: ``ROOT`` is the *unknown* sentinel, not a layer.  Remapping every ROOT module
#: to L6 would assert a placement these shims do not honour — ``state_io`` is
#: imported by L0 base, L2 framework, L3 plugins and L5 intelligence, so calling
#: it "app layer" would turn real layering violations into legal edges.  They
#: stay unknown, and the edges into them are ratcheted by source layer instead
#: (``root_edges`` / ``MAX_ROOT_EDGES``), which is the part that used to be
#: invisible: ``upward_violations`` skips any edge with a ROOT endpoint.
ROOT_MODULES = {
    "amussis.state_io",
    "amussis.state_scoring",
    "amussis.state_score_snapshot",
    "amussis.state_compat",
    "amussis.state",
}

#: Pinned edges from each layer into an unplaced (ROOT) module, keyed by scope.
#:
#: Only ``runtime`` is budgeted.  That is the scope where an edge means "this
#: executes", which is the defect F2 describes; ``all`` additionally counts
#: ``TYPE_CHECKING`` annotations, where the numbers run one higher per layer and
#: nothing can execute.  A scope with no entry here is reported, not judged, so
#: the text report can never print a budget that belongs to a different graph.
#:
#: L0-L5 are the layering violations: a lower layer reaching into a module the
#: model does not place.  L6 and root-to-root edges are measured and printed but
#: deliberately unbudgeted — the app layer wiring state is the designed
#: direction, and budgeting it would make every new command a policy edit.
#: Re-measure after a real change with:
#:     python arch_graph.py --scope runtime --json | jq .root_edges
MAX_ROOT_EDGES = {
    "runtime": {
        "L0 base": 1,
        "L2 languages/_framework": 10,
        "L3 languages/<lang>": 13,
        "L4 engine": 7,
        "L5 intelligence": 13,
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


# --------------------------------------------------------------------------
# Module discovery
# --------------------------------------------------------------------------


def iter_source_files(root: Path) -> list[Path]:
    if not root.is_dir():
        raise SystemExit(f"arch_graph: package root {root} is missing")
    out = []
    for path in root.rglob("*.py"):
        rel = path.relative_to(root)
        if any(part in EXCLUDE_DIRS for part in rel.parts):
            continue
        out.append(path)
    if not out:
        raise SystemExit(
            f"arch_graph: no Python files under {root}; refusing an empty graph"
        )
    return sorted(out)


def module_name(path: Path) -> str:
    rel = path.relative_to(REPO).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


# --------------------------------------------------------------------------
# Import extraction with scope
# --------------------------------------------------------------------------


class _Visitor(ast.NodeVisitor):
    def __init__(self, known: set[str], me: str, is_package: bool = False) -> None:
        self.known = known
        self.me = me
        self.is_package = is_package
        self.edges: list[tuple[str, str]] = []  # (target_module, scope)
        self._scope = "module"
        self._type_checking = False

    # -- scope tracking ---------------------------------------------------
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

    # -- imports ----------------------------------------------------------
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
        if not node.level:
            return node.module or ""
        # Relative import: resolve against this module's package.
        # A package (__init__.py) is itself the base for level=1.
        parts = self.me.split(".")
        pkg_parts = parts if self.is_package else parts[:-1]
        keep = len(pkg_parts) - (node.level - 1)
        if keep <= 0:
            return node.module or ""
        base = ".".join(pkg_parts[:keep])
        if node.module:
            base = f"{base}.{node.module}"
        return base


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
        src = path.read_text(encoding="utf-8", errors="replace")
        try:
            tree = ast.parse(src, filename=str(path))
        except SyntaxError:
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


# --------------------------------------------------------------------------
# Tarjan
# --------------------------------------------------------------------------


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
        # iterative DFS to avoid recursion limits on deep graphs
        work: list[tuple[str, Iterator[str]]] = [
            (start, iter(sorted(adjacency.get(start, ()))))
        ]
        index[start] = low[start] = counter[0]
        counter[0] += 1
        stack.append(start)
        on_stack[start] = True
        while work:
            node, children = work[-1]
            advanced = False
            for child in children:
                if child not in adjacency:
                    continue
                if child not in index:
                    index[child] = low[child] = counter[0]
                    counter[0] += 1
                    stack.append(child)
                    on_stack[child] = True
                    work.append((child, iter(sorted(adjacency.get(child, ())))))
                    advanced = True
                    break
                if on_stack.get(child):
                    low[node] = min(low[node], index[child])
            if advanced:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == index[node]:
                comp = []
                while True:
                    w = stack.pop()
                    on_stack[w] = False
                    comp.append(w)
                    if w == node:
                        break
                sccs.append(comp)
    return sccs


# --------------------------------------------------------------------------
# Analysis
# --------------------------------------------------------------------------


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
            # ``b == ROOT`` is the load-bearing half: an edge into an unplaced
            # module has no direction to judge, so it is skipped here and
            # counted by ``root_edges`` instead.  ``a == ROOT`` cannot fire
            # (ROOT is 99, every layer is < 7) and is kept only so the intent
            # survives a future layer renumbering.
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
        # module-scope + function-local, i.e. everything that actually executes
        # at import time.  ``TYPE_CHECKING`` blocks are excluded: PEP 563 keeps
        # them out of ``sys.modules`` entirely, so they cannot form a runtime
        # cycle.  This is the metric PLAN-B §2.5 targets at 0.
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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--scope", default="all", choices=["all", "runtime", "module", "module+tc"]
    )
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--drop", action="append", default=[], metavar="SRC->DST")
    ap.add_argument("--show-sccs", action="store_true")
    args = ap.parse_args(argv)

    adjacency, scopes = build_graph()
    for spec in args.drop:
        src, _, dst = spec.partition("->")
        src, dst = src.strip(), dst.strip()
        if dst in adjacency.get(src, set()):
            adjacency[src].discard(dst)
        else:
            print(f"!! no edge {src} -> {dst}", file=sys.stderr)

    data = report(adjacency, scopes, scope_filter=args.scope)

    if args.json:
        print(json.dumps(data, indent=2))
        return 0

    print(f"scope={args.scope}  modules={data['modules']}  edges={data['edges']}")
    print(f"SCCs>1={data['sccs_gt1']}  modules_in_cycles={data['modules_in_cycles']}  "
          f"largest={data['largest_scc']}")
    print(f"cross-layer SCCs={len(data['cross_layer_sccs'])}  "
          f"modules={data['cross_layer_module_count']}")
    for comp in data["cross_layer_sccs"]:
        by_layer: dict[str, int] = defaultdict(int)
        for m in comp:
            by_layer[LAYER_NAMES[layer_of(m)]] += 1
        print(f"  SCC[{len(comp)}] {dict(sorted(by_layer.items()))}")
    print("\nlayer matrix (upward edges highlighted by 'upward_violations'):")
    for key, n in data["layer_matrix"].items():
        print(f"  {key:58s} {n:5d}")
    print(f"\nupward violations: {len(data['upward_violations'])}")
    if data["root_edges"]:
        budgets = data["root_edge_budgets"]
        scope_note = f"budgets pinned for scope={next(iter(MAX_ROOT_EDGES))}" if budgets else (
            f"no budgets pinned for scope={args.scope}"
        )
        print(f"\nedges into unplaced (ROOT) modules, by source layer ({scope_note}):")
        for name, n in data["root_edges"].items():
            status = f"budget {budgets[name]}" if name in budgets else "unbudgeted"
            print(f"  {name:28s} {n:5d}  ({status})")
    if args.show_sccs:
        for comp in data["multi_sccs"]:
            print(f"\nSCC[{len(comp)}]")
            for m in comp:
                print(f"   {m}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
