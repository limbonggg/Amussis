"""Determinism tests for ``detect_cycles`` ordering.

The detector used to consume each node's ``imports`` set directly and sort the
resulting SCCs by length alone. Both the DFS traversal order and the tie-break
between equal-length cycles therefore followed Python's per-process string hash
seed, so two scans of identical code could emit the same cycles in a different
order. Cycle order feeds the issue list, which feeds ``state.json`` key
insertion order, so an unchanged scan rewrote the state file.

The contract these tests lock in:

* ``files`` inside an entry is sorted ascending;
* entries are ordered by ``length`` descending, then by the sorted member-path
  tuple ascending.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from amussis.engine.detectors.graph import detect_cycles
from amussis.languages._framework.issue_factories import make_cycle_issues

REPO_ROOT = Path(__file__).resolve().parents[3]

TWO_CYCLES = {
    "a1.py": {"a2.py"},
    "a2.py": {"a1.py"},
    "b1.py": {"b2.py"},
    "b2.py": {"b1.py"},
}


def _graph(
    edges: dict[str, set[str]], node_order: list[str] | None = None
) -> dict[str, dict]:
    """Build a dep graph in an explicit node-insertion order.

    ``node_order`` is the only thing a caller varies: the detector must not let
    it change the reported order.
    """
    nodes = node_order or sorted(
        {node for node, targets in edges.items() for node in (node, *targets)}
    )
    graph: dict[str, dict] = {
        node: {"imports": set(edges.get(node, set())), "importers": set()}
        for node in nodes
    }
    for node, targets in edges.items():
        for target in targets:
            graph[target]["importers"].add(node)
    for entry in graph.values():
        entry["import_count"] = len(entry["imports"])
        entry["importer_count"] = len(entry["importers"])
    return graph


def _order(graph: dict[str, dict]) -> list[list[str]]:
    entries, _ = detect_cycles(graph)
    return [entry["files"] for entry in entries]


def test_equal_length_cycles_follow_member_order_not_insertion_order() -> None:
    """Two 2-cycles: the tie-break is the sorted member tuple, not discovery order.

    ``b1.py`` is inserted first, so pre-fix Tarjan emitted the b-cycle first.
    """
    graph = _graph(TWO_CYCLES, ["b1.py", "b2.py", "a1.py", "a2.py"])

    assert _order(graph) == [["a1.py", "a2.py"], ["b1.py", "b2.py"]]


def test_cycle_order_is_independent_of_graph_insertion_order() -> None:
    """Every permutation of the node order yields the same cycle order."""
    orders = [
        ["a1.py", "a2.py", "b1.py", "b2.py"],
        ["b1.py", "b2.py", "a1.py", "a2.py"],
        ["b2.py", "a1.py", "b1.py", "a2.py"],
        ["a2.py", "b2.py", "b1.py", "a1.py"],
    ]

    results = {tuple(map(tuple, _order(_graph(TWO_CYCLES, order)))) for order in orders}

    assert results == {(("a1.py", "a2.py"), ("b1.py", "b2.py"))}


def test_cycle_order_is_stable_across_hash_seeds() -> None:
    """Two 2-cycles reached through one shared ancestor, in separate processes.

    The ancestor's ``imports`` set is what the pre-fix detector iterated, so its
    order decided which equal-length cycle was reported first — and that order
    changes with ``PYTHONHASHSEED``.
    """
    script = "\n".join(
        [
            "import json",
            "from amussis.engine.detectors.graph import detect_cycles",
            "edges = {",
            "    '0root.py': {'a1.py', 'b1.py'},",
            "    'a1.py': {'a2.py'},",
            "    'a2.py': {'a1.py'},",
            "    'b1.py': {'b2.py'},",
            "    'b2.py': {'b1.py'},",
            "}",
            "nodes = sorted({n for n, ts in edges.items() for n in (n, *ts)})",
            "graph = {n: {'imports': set(edges.get(n, set())), 'importers': set()}",
            "         for n in nodes}",
            "for node, targets in edges.items():",
            "    for target in targets:",
            "        graph[target]['importers'].add(node)",
            "print(json.dumps(",
            "    [e['files'] for e in detect_cycles(graph)[0]],",
            "))",
        ]
    )
    outputs = []
    for seed in ("0", "1", "2", "3"):
        env = dict(os.environ)
        env["PYTHONHASHSEED"] = seed
        env["PYTHONPATH"] = str(REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        result = subprocess.run(
            [sys.executable, "-B", "-c", script],
            cwd=REPO_ROOT,
            env=env,
            text=True,
            capture_output=True,
            timeout=60,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        outputs.append((seed, json.loads(result.stdout)))

    assert len({json.dumps(payload) for _seed, payload in outputs}) == 1, outputs
    assert outputs[0][1] == [["a1.py", "a2.py"], ["b1.py", "b2.py"]]


def test_detected_cycle_set_unchanged_for_distinct_lengths() -> None:
    """Ordering changed; which cycles are detected did not.

    Fixture: a 5-cycle, a 3-cycle, a 2-cycle and an acyclic tail. The set of
    cycles is the pre-fix set; only the order is pinned (longest first).
    """
    edges: dict[str, set[str]] = {
        "z1.py": {"z2.py"},
        "z2.py": {"z3.py"},
        "z3.py": {"z4.py"},
        "z4.py": {"z5.py"},
        "z5.py": {"z1.py"},
        "y1.py": {"y2.py"},
        "y2.py": {"y3.py"},
        "y3.py": {"y1.py"},
        "x1.py": {"x2.py"},
        "x2.py": {"x1.py"},
        "tail.py": {"z1.py"},
    }
    graph = _graph(edges, ["tail.py", "x1.py", "x2.py", "y1.py", "y2.py", "y3.py", "z1.py", "z2.py", "z3.py", "z4.py", "z5.py"])

    entries, total = detect_cycles(graph)

    assert total == 11
    assert [entry["length"] for entry in entries] == [5, 3, 2]
    assert [frozenset(entry["files"]) for entry in entries] == [
        frozenset({"z1.py", "z2.py", "z3.py", "z4.py", "z5.py"}),
        frozenset({"y1.py", "y2.py", "y3.py"}),
        frozenset({"x1.py", "x2.py"}),
    ]
    for entry in entries:
        assert entry["files"] == sorted(entry["files"])


def test_issue_ids_follow_the_documented_cycle_order() -> None:
    """Cycle order becomes issue order, which becomes ``state.json`` key order.

    Building the issues from two graphs that differ only in node-insertion order
    must produce the same id sequence, so an unchanged scan inserts the same
    keys in the same order.
    """
    first = _graph(TWO_CYCLES, ["a1.py", "a2.py", "b1.py", "b2.py"])
    second = _graph(TWO_CYCLES, ["b1.py", "b2.py", "a1.py", "a2.py"])

    def _ids(graph: dict[str, dict]) -> list[str]:
        entries, _ = detect_cycles(graph)
        return [issue["id"] for issue in make_cycle_issues(entries, lambda _msg: None)]

    assert _ids(first) == _ids(second)
