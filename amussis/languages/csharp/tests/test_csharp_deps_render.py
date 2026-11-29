"""Tests for C# dependency graph rendering helpers (detectors/deps_support_render.py).

These assertions used to target ``languages/csharp/deps/cli.py``, a dead near-clone
of the live renderers that also built the graph itself. The rendering bodies were
identical, so the coverage moved to the live module unchanged; the graph-building
delegation is covered against the live ``cmd_deps`` and ``cmd_cycles`` entrypoints.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import amussis.languages.csharp.detectors.deps as deps_mod
import amussis.languages.csharp.detectors.deps_support_render as render_mod

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_args(path="/fake/project", file=None, json_flag=False, top=20, **extra):
    """Build a SimpleNamespace that looks like argparse output."""
    ns = SimpleNamespace(path=path, top=top, **extra)
    if file is not None:
        ns.file = file
    if json_flag:
        ns.json = True
    return ns

# ---------------------------------------------------------------------------
# render_deps_for_graph — single-file mode
# ---------------------------------------------------------------------------

def test_cmd_deps_single_file_text_output(capsys, monkeypatch):
    """When --file is given, display fan-in / fan-out / instability for that file."""
    monkeypatch.setattr(
        render_mod,
        "rel",
        lambda p: "Services/Greeter.cs",
    )
    monkeypatch.setattr(
        render_mod,
        "get_coupling_score",
        lambda filepath, graph: {"fan_in": 3, "fan_out": 1, "instability": 0.25},
    )

    args = _make_args(file="Services/Greeter.cs")
    render_mod.render_deps_for_graph(args, graph={})

    out = capsys.readouterr().out
    assert "Fan-in" in out
    assert "3" in out
    assert "Fan-out" in out
    assert "1" in out
    assert "0.25" in out

def test_cmd_deps_single_file_json_output(capsys, monkeypatch):
    """When --file and --json are given, output is valid JSON with coupling data."""
    monkeypatch.setattr(
        render_mod,
        "rel",
        lambda p: "Program.cs",
    )
    monkeypatch.setattr(
        render_mod,
        "get_coupling_score",
        lambda filepath, graph: {"fan_in": 0, "fan_out": 5, "instability": 1.0},
    )

    args = _make_args(file="Program.cs", json_flag=True)
    render_mod.render_deps_for_graph(args, graph={})

    out = capsys.readouterr().out
    payload = json.loads(out)
    assert payload["file"] == "Program.cs"
    assert payload["fan_in"] == 0
    assert payload["fan_out"] == 5
    assert payload["instability"] == 1.0

# ---------------------------------------------------------------------------
# render_deps_for_graph — overview (no --file)
# ---------------------------------------------------------------------------

def test_cmd_deps_overview_text_output(capsys, monkeypatch):
    """Without --file, show a table of top files sorted by importer count."""
    monkeypatch.setattr(
        render_mod,
        "rel",
        lambda p: p.split("/")[-1],
    )

    graph = {
        "/fake/A.cs": {"importer_count": 5, "import_count": 1},
        "/fake/B.cs": {"importer_count": 2, "import_count": 3},
        "/fake/C.cs": {"importer_count": 0, "import_count": 0},
    }
    args = _make_args()
    render_mod.render_deps_for_graph(args, graph=graph)

    out = capsys.readouterr().out
    assert "3 files" in out
    # A.cs should appear before B.cs (sorted by descending importer_count)
    pos_a = out.index("A.cs")
    pos_b = out.index("B.cs")
    assert pos_a < pos_b

def test_cmd_deps_overview_json_output(capsys, monkeypatch):
    """Without --file, --json produces valid JSON with correct entry structure."""
    monkeypatch.setattr(
        render_mod,
        "rel",
        lambda p: p.split("/")[-1],
    )

    graph = {
        "/fake/A.cs": {"importer_count": 5, "import_count": 1},
        "/fake/B.cs": {"importer_count": 2, "import_count": 3},
    }
    args = _make_args(json_flag=True)
    render_mod.render_deps_for_graph(args, graph=graph)

    out = capsys.readouterr().out
    payload = json.loads(out)
    assert payload["files"] == 2
    assert len(payload["entries"]) == 2
    # First entry should be A.cs (highest importer_count)
    assert payload["entries"][0]["file"] == "A.cs"
    assert payload["entries"][0]["importers"] == 5
    assert payload["entries"][0]["imports"] == 1

def test_cmd_deps_overview_respects_top_limit(capsys, monkeypatch):
    """--top limits what is SHOWN: the JSON payload stays complete, the table truncates."""
    monkeypatch.setattr(
        render_mod,
        "rel",
        lambda p: p.split("/")[-1],
    )

    graph = {
        f"/fake/{i}.cs": {"importer_count": 10 - i, "import_count": i}
        for i in range(10)
    }

    # Machine payload: complete regardless of --top. The canonical envelope
    # pins count == len(entries), so a payload truncated to the top rows
    # would disagree with its own count.
    args = _make_args(json_flag=True, top=3)
    render_mod.render_deps_for_graph(args, graph=graph)

    payload = json.loads(capsys.readouterr().out)
    assert payload["count"] == 10
    assert len(payload["entries"]) == 10

    # Human table: --top still caps the rendered rows at 3.
    args = _make_args(top=3)
    render_mod.render_deps_for_graph(args, graph=graph)

    out = capsys.readouterr().out
    assert "C# dependency graph: 10 files" in out
    table_rows = [line for line in out.splitlines() if ".cs" in line]
    assert len(table_rows) == 3

def test_cmd_deps_overview_empty_graph(capsys, monkeypatch):
    """An empty graph prints the header but no table rows."""
    monkeypatch.setattr(
        render_mod,
        "rel",
        lambda p: p,
    )

    args = _make_args()
    render_mod.render_deps_for_graph(args, graph={})

    out = capsys.readouterr().out
    assert "0 files" in out

# ---------------------------------------------------------------------------
# render_cycles_for_graph
# ---------------------------------------------------------------------------

def test_cmd_cycles_no_cycles_text(capsys, monkeypatch):
    """When there are no cycles, print a green message."""
    monkeypatch.setattr(
        render_mod,
        "detect_cycles",
        lambda graph: ([], 0),
    )

    args = _make_args()
    render_mod.render_cycles_for_graph(args, graph={})

    out = capsys.readouterr().out
    assert "No import cycles" in out

def test_cmd_cycles_with_cycles_text(capsys, monkeypatch):
    """Cycles are printed with file count and file names."""
    monkeypatch.setattr(
        render_mod,
        "rel",
        lambda p: p.split("/")[-1],
    )
    monkeypatch.setattr(
        render_mod,
        "detect_cycles",
        lambda graph: (
            [{"length": 3, "files": ["/fake/A.cs", "/fake/B.cs", "/fake/C.cs"]}],
            3,
        ),
    )

    args = _make_args()
    render_mod.render_cycles_for_graph(args, graph={})

    out = capsys.readouterr().out
    assert "1" in out  # count
    assert "[3 files]" in out
    assert "A.cs" in out
    assert "B.cs" in out
    assert "C.cs" in out

def test_cmd_cycles_json_output(capsys, monkeypatch):
    """--json produces valid JSON with cycle entries."""
    monkeypatch.setattr(
        render_mod,
        "rel",
        lambda p: p.split("/")[-1],
    )
    monkeypatch.setattr(
        render_mod,
        "detect_cycles",
        lambda graph: (
            [
                {"length": 2, "files": ["/fake/A.cs", "/fake/B.cs"]},
                {"length": 3, "files": ["/fake/C.cs", "/fake/D.cs", "/fake/E.cs"]},
            ],
            5,
        ),
    )

    args = _make_args(json_flag=True)
    render_mod.render_cycles_for_graph(args, graph={})

    payload = json.loads(capsys.readouterr().out)
    assert payload["count"] == 2
    assert len(payload["cycles"]) == 2
    assert payload["cycles"][0]["length"] == 2
    assert payload["cycles"][0]["files"] == ["A.cs", "B.cs"]

def test_cmd_cycles_truncates_long_cycles(capsys, monkeypatch):
    """Cycles with more than 6 files get truncated with a '+N' suffix."""
    long_files = [f"/fake/{chr(65 + i)}.cs" for i in range(10)]
    monkeypatch.setattr(
        render_mod,
        "rel",
        lambda p: p.split("/")[-1],
    )
    monkeypatch.setattr(
        render_mod,
        "detect_cycles",
        lambda graph: (
            [{"length": 10, "files": long_files}],
            10,
        ),
    )

    args = _make_args()
    render_mod.render_cycles_for_graph(args, graph={})

    out = capsys.readouterr().out
    assert "[10 files]" in out
    assert "+4" in out  # 10 - 6 = 4 extra files

def test_cmd_cycles_respects_top_limit(capsys, monkeypatch):
    """The --top flag limits how many cycles appear in text output."""
    cycles = [
        {"length": 2, "files": [f"/fake/{i}a.cs", f"/fake/{i}b.cs"]}
        for i in range(10)
    ]
    monkeypatch.setattr(
        render_mod,
        "rel",
        lambda p: p.split("/")[-1],
    )
    monkeypatch.setattr(
        render_mod,
        "detect_cycles",
        lambda graph: (cycles, 20),
    )

    args = _make_args(top=3)
    render_mod.render_cycles_for_graph(args, graph={})

    out = capsys.readouterr().out
    # Only first 3 cycles printed; the remaining 7 should not appear
    assert "Import cycles: 10" in out
    count = out.count("[2 files]")
    assert count == 3

# ---------------------------------------------------------------------------
# Command entrypoints — graph builder delegation
# ---------------------------------------------------------------------------

def test_cmd_deps_passes_path_and_roslyn_to_builder():
    """cmd_deps builds the graph from --path and the resolved roslyn command."""
    captured = {}

    def fake_build(path, *, roslyn_cmd=None):
        captured["path"] = path
        captured["roslyn_cmd"] = roslyn_cmd
        return {}

    args = _make_args(path="/my/project")
    original_build = deps_mod.build_dep_graph
    original_resolve = deps_mod.resolve_roslyn_cmd_from_args
    try:
        deps_mod.build_dep_graph = fake_build
        deps_mod.resolve_roslyn_cmd_from_args = lambda a: "my-roslyn"
        deps_mod.cmd_deps(args)
    finally:
        deps_mod.build_dep_graph = original_build
        deps_mod.resolve_roslyn_cmd_from_args = original_resolve

    assert captured["path"] == Path("/my/project")
    assert captured["roslyn_cmd"] == "my-roslyn"


def test_cmd_cycles_passes_path_and_roslyn_to_builder():
    """cmd_cycles builds the graph from --path and the resolved roslyn command."""
    captured = {}

    def fake_build(path, *, roslyn_cmd=None):
        captured["path"] = path
        captured["roslyn_cmd"] = roslyn_cmd
        return {}

    args = _make_args(path="/my/project")
    original_build = deps_mod.build_dep_graph
    original_resolve = deps_mod.resolve_roslyn_cmd_from_args
    try:
        deps_mod.build_dep_graph = fake_build
        deps_mod.resolve_roslyn_cmd_from_args = lambda a: "my-roslyn"
        deps_mod.cmd_cycles(args)
    finally:
        deps_mod.build_dep_graph = original_build
        deps_mod.resolve_roslyn_cmd_from_args = original_resolve

    assert captured["path"] == Path("/my/project")
    assert captured["roslyn_cmd"] == "my-roslyn"
