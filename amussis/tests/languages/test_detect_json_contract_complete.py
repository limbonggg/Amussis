"""Contract tests for the remaining ``detect --json`` payloads (Wave 65, B5b).

``test_detect_json_contract.py`` pins the canonical envelope for the Python
and framework-registry commands. This module pins the SAME envelope for the
payloads that still deviated: TypeScript ``deps``/``cycles``, C#
``deps``/``cycles`` and the framework ``smells`` factory -- ``count`` equal
to ``len(entries)``, the machine payload COMPLETE (``--top`` limits only the
human table), and the legacy keys (``files`` / ``cycles``) kept as aliases
with their old meaning.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest  # noqa: F401  (fixture parameter names resolve via conftest)

import amussis.languages._framework.commands.base as framework_base_mod
import amussis.languages.csharp.detectors.deps_support_render as csharp_render_mod
import amussis.languages.typescript.detectors.deps as ts_deps_mod

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _ts_graph(root: Path, count: int) -> dict[str, dict]:
    """``count`` TS files, each over the >5 coupling threshold, distinct totals."""
    graph: dict[str, dict] = {}
    for index in range(count):
        filepath = str((root / f"mod{index}.ts").resolve())
        graph[filepath] = {
            "imports": set(),
            "importers": set(),
            "import_count": 6 + index,
            "importer_count": 0,
        }
    return graph


def _ts_cycles(root: Path, count: int) -> list[dict]:
    return [
        {
            "length": 2,
            "files": [
                str((root / f"cycle{index}_a.ts").resolve()),
                str((root / f"cycle{index}_b.ts").resolve()),
            ],
        }
        for index in range(count)
    ]


def _cs_graph(count: int) -> dict[str, dict]:
    """``count`` C# files with distinct importer counts, most-imported first."""
    return {
        f"/fake/mod{index}.cs": {"importer_count": count - index, "import_count": index}
        for index in range(count)
    }


def _cs_cycles(count: int) -> list[dict]:
    return [
        {
            "length": 2,
            "files": [f"/fake/cycle{index}_a.cs", f"/fake/cycle{index}_b.cs"],
        }
        for index in range(count)
    ]


def _smells(count: int) -> list[dict]:
    return [
        {
            "id": f"smell_{index}",
            "label": f"smell {index}",
            "severity": "medium",
            "count": index + 1,
            "files": index + 1,
            "matches": [],
        }
        for index in range(count)
    ]


def _payload(capsys) -> dict:
    """Read stdout as a parsed JSON object (the payload must parse)."""
    return json.loads(capsys.readouterr().out)


# ---------------------------------------------------------------------------
# TypeScript deps
# ---------------------------------------------------------------------------


def test_ts_deps_json_payload_uses_canonical_envelope(
    monkeypatch, capsys, tmp_path, set_project_root
) -> None:
    """TS ``detect deps --json`` emits ``count`` + ``entries``, complete."""
    graph = _ts_graph(tmp_path, 7)
    monkeypatch.setattr(ts_deps_mod, "build_dep_graph", lambda _path: graph)

    ts_deps_mod.cmd_deps(SimpleNamespace(path=str(tmp_path), json=True, top=3))

    payload = _payload(capsys)
    assert payload["count"] == len(payload["entries"]) == 7
    assert all(
        set(entry) == {"file", "fan_in", "fan_out", "total"}
        for entry in payload["entries"]
    )
    # Highest coupling first (the detector's ordering, unchanged).
    assert payload["entries"][0]["total"] == max(
        entry["total"] for entry in payload["entries"]
    )


def test_ts_deps_json_payload_is_not_truncated_by_top(
    monkeypatch, capsys, tmp_path, set_project_root
) -> None:
    """``--top`` is a display limit; the TS machine payload keeps every file."""
    graph = _ts_graph(tmp_path, 7)
    monkeypatch.setattr(ts_deps_mod, "build_dep_graph", lambda _path: graph)

    ts_deps_mod.cmd_deps(SimpleNamespace(path=str(tmp_path), json=True, top=3))

    payload = _payload(capsys)
    assert len(payload["entries"]) == 7  # top=3 did not shorten the payload


def test_ts_deps_human_table_rows_follow_top(
    monkeypatch, capsys, tmp_path, set_project_root
) -> None:
    """``--top N`` still truncates the human table to N rows."""
    graph = _ts_graph(tmp_path, 7)
    monkeypatch.setattr(ts_deps_mod, "build_dep_graph", lambda _path: graph)
    captured: list[list] = []
    monkeypatch.setattr(
        ts_deps_mod, "print_table", lambda _columns, rows, _widths: captured.append(rows)
    )

    ts_deps_mod.cmd_deps(SimpleNamespace(path=str(tmp_path), json=False, top=3))

    out = capsys.readouterr().out
    assert "Most coupled files: 7 with >5 connections" in out
    assert len(captured[-1]) == 3


# ---------------------------------------------------------------------------
# TypeScript cycles
# ---------------------------------------------------------------------------


def test_ts_cycles_json_payload_uses_canonical_envelope(
    monkeypatch, capsys, tmp_path, set_project_root
) -> None:
    """TS ``detect cycles --json`` adds ``entries``; ``cycles`` stays an alias."""
    cycles = _ts_cycles(tmp_path, 10)
    monkeypatch.setattr(ts_deps_mod, "build_dep_graph", lambda _path: {})
    monkeypatch.setattr(ts_deps_mod, "detect_cycles", lambda _graph: (cycles, len(cycles)))

    ts_deps_mod.cmd_cycles(SimpleNamespace(path=str(tmp_path), json=True, top=3))

    payload = _payload(capsys)
    assert payload["count"] == len(payload["entries"]) == 10
    # Legacy alias of "entries": the payload used to carry the cycles here.
    assert payload["cycles"] == payload["entries"]
    assert all(set(entry) == {"length", "files"} for entry in payload["entries"])


def test_ts_cycles_human_rows_follow_top(
    monkeypatch, capsys, tmp_path, set_project_root
) -> None:
    """``--top N`` still truncates the human cycle listing to N rows."""
    cycles = _ts_cycles(tmp_path, 10)
    monkeypatch.setattr(ts_deps_mod, "build_dep_graph", lambda _path: {})
    monkeypatch.setattr(ts_deps_mod, "detect_cycles", lambda _graph: (cycles, len(cycles)))

    ts_deps_mod.cmd_cycles(SimpleNamespace(path=str(tmp_path), json=False, top=3))

    out = capsys.readouterr().out
    assert "Import cycles: 10" in out
    assert out.count("Cycle ") == 3


# ---------------------------------------------------------------------------
# C# deps
# ---------------------------------------------------------------------------


def test_csharp_deps_json_payload_uses_canonical_envelope(monkeypatch, capsys) -> None:
    """C# ``detect deps --json`` emits ``count`` + ``entries``; ``files`` stays an alias."""
    monkeypatch.setattr(csharp_render_mod, "rel", lambda p: p.split("/")[-1])
    graph = _cs_graph(10)

    csharp_render_mod.render_deps_for_graph(
        SimpleNamespace(path="/fake", json=True, top=3), graph=graph
    )

    payload = _payload(capsys)
    assert payload["count"] == len(payload["entries"]) == 10
    # Legacy alias of "count": the payload used to carry the file count only.
    assert payload["files"] == payload["count"] == 10
    assert all(
        set(entry) == {"file", "importers", "imports"} for entry in payload["entries"]
    )
    # Most-imported first (the renderer's ordering, unchanged).
    assert payload["entries"][0]["file"] == "mod0.cs"
    assert payload["entries"][0]["importers"] == 10


def test_csharp_deps_json_payload_is_not_truncated_by_top(monkeypatch, capsys) -> None:
    """``--top`` is a display limit; the C# machine payload keeps every file."""
    monkeypatch.setattr(csharp_render_mod, "rel", lambda p: p.split("/")[-1])
    graph = _cs_graph(10)

    csharp_render_mod.render_deps_for_graph(
        SimpleNamespace(path="/fake", json=True, top=3), graph=graph
    )

    payload = _payload(capsys)
    assert len(payload["entries"]) == 10  # top=3 did not shorten the payload


def test_csharp_deps_human_table_rows_follow_top(monkeypatch, capsys) -> None:
    """``--top N`` still truncates the human table to N rows."""
    monkeypatch.setattr(csharp_render_mod, "rel", lambda p: p.split("/")[-1])
    captured: list[list] = []
    monkeypatch.setattr(
        csharp_render_mod,
        "print_table",
        lambda _columns, rows, _widths: captured.append(rows),
    )
    graph = _cs_graph(10)

    csharp_render_mod.render_deps_for_graph(
        SimpleNamespace(path="/fake", json=False, top=3), graph=graph
    )

    out = capsys.readouterr().out
    assert "C# dependency graph: 10 files" in out
    assert len(captured[-1]) == 3


# ---------------------------------------------------------------------------
# C# cycles
# ---------------------------------------------------------------------------


def test_csharp_cycles_json_payload_uses_canonical_envelope(monkeypatch, capsys) -> None:
    """C# ``detect cycles --json`` adds ``entries``; ``cycles`` stays an alias."""
    monkeypatch.setattr(csharp_render_mod, "rel", lambda p: p.split("/")[-1])
    cycles = _cs_cycles(10)
    monkeypatch.setattr(
        csharp_render_mod, "detect_cycles", lambda _graph: (cycles, len(cycles))
    )

    csharp_render_mod.render_cycles_for_graph(
        SimpleNamespace(path="/fake", json=True, top=3), graph={}
    )

    payload = _payload(capsys)
    assert payload["count"] == len(payload["entries"]) == 10
    # Legacy alias of "entries": the payload used to carry the cycles here.
    assert payload["cycles"] == payload["entries"]
    assert all(set(entry) == {"length", "files"} for entry in payload["entries"])


def test_csharp_cycles_human_rows_follow_top(monkeypatch, capsys) -> None:
    """``--top N`` still truncates the human cycle listing to N rows."""
    monkeypatch.setattr(csharp_render_mod, "rel", lambda p: p.split("/")[-1])
    cycles = _cs_cycles(10)
    monkeypatch.setattr(
        csharp_render_mod, "detect_cycles", lambda _graph: (cycles, len(cycles))
    )

    csharp_render_mod.render_cycles_for_graph(
        SimpleNamespace(path="/fake", json=False, top=3), graph={}
    )

    out = capsys.readouterr().out
    assert "Import cycles: 10" in out
    assert out.count("[2 files]") == 3


# ---------------------------------------------------------------------------
# Framework smells factory
# ---------------------------------------------------------------------------


def test_framework_smells_json_payload_uses_canonical_envelope(capsys) -> None:
    """The framework ``smells`` factory adds ``count`` to its entries payload."""
    entries = _smells(5)
    cmd = framework_base_mod.make_cmd_smells(
        detect_smells_fn=lambda _path: (entries, len(entries))
    )

    cmd(SimpleNamespace(path="/fake", json=True, top=2))

    payload = _payload(capsys)
    assert payload["count"] == len(payload["entries"]) == 5
    assert payload["entries"] == entries  # complete, passed through unchanged


def test_framework_smells_human_table_rows_follow_top(monkeypatch, capsys) -> None:
    """``--top N`` still truncates the human table to N rows."""
    entries = _smells(5)
    captured: list[list] = []
    monkeypatch.setattr(
        framework_base_mod,
        "print_table",
        lambda _columns, rows, _widths: captured.append(rows),
    )
    cmd = framework_base_mod.make_cmd_smells(
        detect_smells_fn=lambda _path: (entries, len(entries))
    )

    cmd(SimpleNamespace(path="/fake", json=False, top=2))

    out = capsys.readouterr().out
    assert "Code smells: 15 instances across 5 patterns" in out
    assert len(captured[-1]) == 2
