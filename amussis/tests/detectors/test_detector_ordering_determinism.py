"""Determinism tests for detector entry ordering.

Detector entries become issues, and issue order becomes ``state.json`` key
insertion order. A detector that sorts on a non-total key therefore rewrites
the state file on every run whenever the tied entries were produced in a
different order — which happens as soon as the tie is resolved by iterating a
``set`` (arbitrary, ``PYTHONHASHSEED``-dependent) or by graph insertion order.

Two families of that defect are pinned here:

* ``detect_cross_tool_imports`` sorted by ``(source_tool, file)`` only. One
  file can import from several other tools, so those entries tied and the tie
  followed ``entry["imports"]``, a set.
* ``detect_single_use_abstractions``, ``detect_orphaned_files`` and
  ``detect_boundary_candidates`` sorted by ``-loc`` only, so equal-sized
  entries tied and the tie followed graph insertion order. That is
  deterministic today only because ``find_source_files`` returns sorted keys;
  it is one unsorted builder away from the same drift.

The contract these tests lock in:

* cross-tool entries: ``source_tool``, then ``file``, then ``target``, then
  ``target_tool`` ascending;
* single-use / orphaned / boundary candidates: ``loc`` descending, then
  ``file`` ascending.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from amussis.engine.detectors import coupling as coupling_mod
from amussis.engine.detectors.coupling import (
    detect_boundary_candidates,
    detect_coupling_violations,
    detect_cross_tool_imports,
)
from amussis.engine.detectors.orphaned import (
    OrphanedDetectionOptions,
    detect_orphaned_files,
)
from amussis.engine.detectors.single_use import detect_single_use_abstractions

REPO_ROOT = Path(__file__).resolve().parents[3]

TOOLS_PREFIX = "src/tools/"


class _DescendingSet(set[str]):
    """A ``set`` whose iteration order is pinned to descending.

    ``set`` iteration order is arbitrary and changes with ``PYTHONHASHSEED``.
    The detectors consume ``entry["imports"]`` / ``entry["importers"]``
    directly, so pinning the order here makes the pre-fix tie reproducible in
    a single process instead of leaving the regression test to chance.
    """

    def __iter__(self):
        return iter(sorted(set.__iter__(self), reverse=True))


def _graph_entry(
    *,
    imports: set[str] | None = None,
    importers: set[str] | None = None,
    import_count: int = 0,
    importer_count: int = 0,
) -> dict:
    return {
        "imports": imports if imports is not None else set(),
        "importers": importers if importers is not None else set(),
        "import_count": import_count,
        "importer_count": importer_count,
    }


def _write_lines(path: Path, lines: int = 40) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(f"line {i}" for i in range(lines)), encoding="utf-8")
    return path


def _identity_rel(path) -> str:
    return str(path)


# ---------------------------------------------------------------------------
# D1: detect_cross_tool_imports
# ---------------------------------------------------------------------------


def test_cross_tool_entries_tie_on_source_tool_and_file_order_by_target(
    monkeypatch,
) -> None:
    """One file importing two other tools must order its two entries by target.

    ``imports`` is pinned to descending iteration so the pre-fix sort — which
    ties on ``(source_tool, file)`` — reports ``viewer`` before ``dashboard``.
    """
    monkeypatch.setattr(coupling_mod, "rel", _identity_rel)
    file = f"{TOOLS_PREFIX}editor/main.ts"
    graph = {
        file: _graph_entry(
            imports=_DescendingSet(
                {
                    f"{TOOLS_PREFIX}viewer/a.ts",
                    f"{TOOLS_PREFIX}dashboard/b.ts",
                }
            )
        ),
    }

    entries, _ = detect_cross_tool_imports(Path("/project"), graph, TOOLS_PREFIX)

    assert [entry["source_tool"] for entry in entries] == ["editor", "editor"]
    assert [entry["file"] for entry in entries] == [file, file]
    assert [entry["target"] for entry in entries] == [
        f"{TOOLS_PREFIX}dashboard/b.ts",
        f"{TOOLS_PREFIX}viewer/a.ts",
    ]


def test_cross_tool_entries_tie_on_target_fall_back_to_target_tool(
    monkeypatch,
) -> None:
    """Even a target collapse must not leave two entries tied.

    ``rel`` normally maps two spellings of one file to one path, and in the
    symlink case it can map paths owned by different tools to one path. The
    sort therefore carries ``target_tool`` as its last component; this pins
    that the remaining tie is broken there rather than by set order.
    """
    monkeypatch.setattr(coupling_mod, "rel", lambda _path: "src/tools/shared/x.ts")
    file = f"{TOOLS_PREFIX}editor/main.ts"
    graph = {
        file: _graph_entry(
            imports=_DescendingSet(
                {
                    f"{TOOLS_PREFIX}viewer/x.ts",
                    f"{TOOLS_PREFIX}dashboard/x.ts",
                }
            )
        ),
    }

    entries, _ = detect_cross_tool_imports(Path("/project"), graph, TOOLS_PREFIX)

    assert [(entry["target"], entry["target_tool"]) for entry in entries] == [
        ("src/tools/shared/x.ts", "dashboard"),
        ("src/tools/shared/x.ts", "viewer"),
    ]


def test_coupling_violations_tie_on_file_and_target_fall_back_to_tool(
    monkeypatch,
) -> None:
    """Two shared→tools edges that collapse to one target still order by tool.

    ``rel`` resolves symlinks, so a symlinked file can report one target while
    ``tool`` still names the path as written. The pre-fix ``(file, target)``
    key tied there and the order followed the ``imports`` set.
    """
    monkeypatch.setattr(coupling_mod, "rel", lambda _path: "src/tools/editor/x.ts")
    shared_prefix = "src/shared/"
    tools_prefix = TOOLS_PREFIX
    graph = {
        "src/shared/widget.ts": _graph_entry(
            imports=_DescendingSet(
                {
                    f"{tools_prefix}viewer/x.ts",
                    f"{tools_prefix}editor/x.ts",
                }
            )
        ),
    }

    entries, _ = detect_coupling_violations(
        Path("/project"), graph, shared_prefix, tools_prefix
    )

    assert [(entry["target"], entry["tool"]) for entry in entries] == [
        ("src/tools/editor/x.ts", "editor"),
        ("src/tools/editor/x.ts", "viewer"),
    ]


def test_cross_tool_detected_set_unchanged_and_order_total(monkeypatch) -> None:
    """The fix is ordering-only: the detected set is exactly the pre-fix set.

    The expected set is what the old ``(source_tool, file)`` sort produced —
    the same entries, in an order that could vary between runs.
    """
    monkeypatch.setattr(coupling_mod, "rel", _identity_rel)
    editor_file = f"{TOOLS_PREFIX}editor/main.ts"
    viewer_file = f"{TOOLS_PREFIX}viewer/main.ts"
    graph = {
        # Insertion order is deliberately not the output order.
        viewer_file: _graph_entry(imports={f"{TOOLS_PREFIX}editor/helpers.ts"}),
        editor_file: _graph_entry(
            imports=_DescendingSet(
                {
                    f"{TOOLS_PREFIX}viewer/a.ts",
                    f"{TOOLS_PREFIX}dashboard/b.ts",
                    f"{TOOLS_PREFIX}editor/self.ts",  # same tool: no violation
                }
            )
        ),
        f"{TOOLS_PREFIX}editor/aux.ts": _graph_entry(
            imports={f"{TOOLS_PREFIX}viewer/aux.ts"}
        ),
        "src/shared/utils.ts": _graph_entry(
            imports={f"{TOOLS_PREFIX}editor/x.ts"}  # outside tools: ignored
        ),
    }

    entries, counts = detect_cross_tool_imports(Path("/project"), graph, TOOLS_PREFIX)

    detected = {
        (entry["source_tool"], entry["file"], entry["target"], entry["target_tool"])
        for entry in entries
    }
    assert detected == {
        ("editor", editor_file, f"{TOOLS_PREFIX}dashboard/b.ts", "dashboard"),
        ("editor", editor_file, f"{TOOLS_PREFIX}viewer/a.ts", "viewer"),
        ("editor", f"{TOOLS_PREFIX}editor/aux.ts", f"{TOOLS_PREFIX}viewer/aux.ts", "viewer"),
        ("viewer", viewer_file, f"{TOOLS_PREFIX}editor/helpers.ts", "editor"),
    }
    assert len(entries) == len(detected)
    assert counts.violating_edges == 4
    assert counts.eligible_edges == 5  # the same-tool edge is eligible, not violating
    assert [entry["source_tool"] for entry in entries] == [
        "editor",
        "editor",
        "editor",
        "viewer",
    ]
    # Ordered by file within the tool: aux.ts precedes main.ts.
    assert entries[0]["file"] == f"{TOOLS_PREFIX}editor/aux.ts"
    # Within main.ts the two tied entries are ordered by target.
    main_entries = [entry for entry in entries if entry["file"] == editor_file]
    assert [entry["target"] for entry in main_entries] == [
        f"{TOOLS_PREFIX}dashboard/b.ts",
        f"{TOOLS_PREFIX}viewer/a.ts",
    ]


def test_cross_tool_order_is_stable_across_hash_seeds() -> None:
    """Same graph, different ``PYTHONHASHSEED`` values: identical output.

    The set of imports is what the pre-fix sort tied on, so its iteration
    order decided which of the two entries for ``main.ts`` came first. Seeds 0
    and 1 produced the two different orders pre-fix.
    """
    script = "\n".join(
        [
            "import json",
            "from pathlib import Path",
            "import amussis.engine.detectors.coupling as coupling_mod",
            "coupling_mod.rel = lambda path: str(path)",
            "file = 'src/tools/editor/main.ts'",
            "graph = {file: {'imports': {",
            "    'src/tools/viewer/a.ts',",
            "    'src/tools/dashboard/b.ts',",
            "}, 'importers': set(), 'import_count': 0, 'importer_count': 0}}",
            "entries, _ = coupling_mod.detect_cross_tool_imports(",
            "    Path('/project'), graph, 'src/tools/'",
            ")",
            "print(json.dumps([",
            "    [e['source_tool'], e['file'], e['target'], e['target_tool']]",
            "    for e in entries",
            "]))",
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
    assert outputs[0][1] == [
        ["editor", "src/tools/editor/main.ts", "src/tools/dashboard/b.ts", "dashboard"],
        ["editor", "src/tools/editor/main.ts", "src/tools/viewer/a.ts", "viewer"],
    ]


# ---------------------------------------------------------------------------
# D3: -loc sorts that need a path tie-break
# ---------------------------------------------------------------------------


def test_single_use_equal_loc_orders_by_file(tmp_path) -> None:
    """Two equal-sized single-use files are ordered by path, not insertion."""
    later = _write_lines(tmp_path / "b_util.py")
    earlier = _write_lines(tmp_path / "a_util.py")
    importer = str(tmp_path / "consumer.py")
    graph = {
        # Reverse alphabetical insertion: pre-fix this is the output order.
        str(later): _graph_entry(importers={importer}, importer_count=1),
        str(earlier): _graph_entry(importers={importer}, importer_count=1),
    }

    entries, total = detect_single_use_abstractions(
        tmp_path, graph, barrel_names=set()
    )

    assert total == 2
    assert {entry["file"] for entry in entries} == {str(later), str(earlier)}
    assert [entry["loc"] for entry in entries] == [40, 40]
    assert [entry["file"] for entry in entries] == [str(earlier), str(later)]


def test_orphaned_equal_loc_orders_by_file(tmp_path) -> None:
    """Two equal-sized orphans are ordered by path, not insertion."""
    later = _write_lines(tmp_path / "b_orphan.py")
    earlier = _write_lines(tmp_path / "a_orphan.py")
    graph = {
        str(later): _graph_entry(),
        str(earlier): _graph_entry(),
    }

    entries, total = detect_orphaned_files(
        tmp_path,
        graph,
        [".py"],
        OrphanedDetectionOptions(detect_frameworks=False),
    )

    assert total == 2
    assert {entry["file"] for entry in entries} == {str(later), str(earlier)}
    assert [entry["loc"] for entry in entries] == [40, 40]
    assert [entry["file"] for entry in entries] == [str(earlier), str(later)]


def test_boundary_candidates_equal_loc_orders_by_file(tmp_path) -> None:
    """Two equal-sized boundary candidates are ordered by path, not insertion."""
    shared_prefix = str(tmp_path / "src" / "shared") + "/"
    tools_prefix = str(tmp_path / "src" / "tools") + "/"
    later = _write_lines(Path(shared_prefix) / "b_widget.ts")
    earlier = _write_lines(Path(shared_prefix) / "a_widget.ts")
    sole_importer = f"{tools_prefix}editor/main.ts"
    graph = {
        str(later): _graph_entry(importers={sole_importer}, importer_count=1),
        str(earlier): _graph_entry(importers={sole_importer}, importer_count=1),
    }

    entries, total_shared = detect_boundary_candidates(
        tmp_path,
        graph,
        shared_prefix,
        tools_prefix,
        skip_basenames={"index.ts"},
    )

    assert total_shared == 2
    assert {entry["file"] for entry in entries} == {str(later), str(earlier)}
    assert [entry["loc"] for entry in entries] == [40, 40]
    assert [entry["file"] for entry in entries] == [str(earlier), str(later)]
