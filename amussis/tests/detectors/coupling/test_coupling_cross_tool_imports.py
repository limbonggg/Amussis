"""Cross-tool import detector tests for coupling analysis."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch

import pytest

from amussis.engine.detectors.coupling import detect_cross_tool_imports
from amussis.tests.detectors.coupling._coupling_test_helpers import (
    graph_entry as _graph_entry,
    write_file as _write_file,
)

SHARED_PREFIX = "/project/src/shared/"
TOOLS_PREFIX = "/project/src/tools/"


def _detect_tools(
    graph: dict,
    *,
    root: Path = Path("/project"),
    tools_prefix: str = TOOLS_PREFIX,
    rel_side_effect: Callable[[str], str] | None = None,
):
    """Run detect_cross_tool_imports with rel anchored at the test root."""
    normalize = rel_side_effect or (lambda p: p.replace("/project/", ""))
    with patch("amussis.engine.detectors.coupling.rel", side_effect=normalize):
        return detect_cross_tool_imports(root, graph, tools_prefix)


class TestDetectCrossToolImports:
    """Tests for tools/A importing from tools/B detection."""

    def test_finds_cross_tool_imports(self):
        """Importing from a different tool is a cross-tool violation."""
        graph = {
            f"{TOOLS_PREFIX}editor/main.ts": _graph_entry(
                imports={f"{TOOLS_PREFIX}viewer/utils.ts"},
            ),
        }

        entries, total_edges = _detect_tools(graph)

        assert len(entries) == 1
        assert entries[0]["source_tool"] == "editor"
        assert entries[0]["target_tool"] == "viewer"
        assert entries[0]["direction"] == "tools\u2192tools"
        assert total_edges.eligible_edges == 1

    def test_same_tool_imports_counted_as_edges_not_violations(self):
        """Same-tool imports count toward total_edges but are not violations."""
        graph = {
            f"{TOOLS_PREFIX}editor/main.ts": _graph_entry(
                imports={f"{TOOLS_PREFIX}editor/helpers.ts"},
            ),
        }

        entries, total_edges = _detect_tools(graph)

        assert entries == []
        assert total_edges.eligible_edges == 1

    def test_returns_entries_and_total_edges(self):
        """Return tuple is (violation_entries, total_cross_tool_edges)."""
        graph = {
            f"{TOOLS_PREFIX}editor/a.ts": _graph_entry(
                imports={
                    f"{TOOLS_PREFIX}viewer/b.ts",
                    f"{TOOLS_PREFIX}editor/c.ts",
                },
            ),
        }

        entries, total_edges = _detect_tools(graph)

        assert len(entries) == 1
        assert total_edges.eligible_edges == 2

    def test_non_tools_files_ignored(self):
        """Files outside tools/ prefix are not checked."""
        graph = {
            f"{SHARED_PREFIX}utils.ts": _graph_entry(
                imports={f"{TOOLS_PREFIX}editor/a.ts"},
            ),
        }

        entries, total_edges = _detect_tools(graph)

        assert entries == []
        assert total_edges.eligible_edges == 0

    def test_root_level_tools_file_skipped(self):
        """Files directly under tools/ (no sub-path) are skipped."""
        graph = {
            f"{TOOLS_PREFIX}config.ts": _graph_entry(
                imports={f"{TOOLS_PREFIX}editor/a.ts"},
            ),
        }

        entries, total_edges = _detect_tools(graph)

        assert entries == []
        assert total_edges.eligible_edges == 0

    def test_imports_to_non_tools_not_counted(self):
        """Imports pointing outside tools/ are not counted at all."""
        graph = {
            f"{TOOLS_PREFIX}editor/main.ts": _graph_entry(
                imports={f"{SHARED_PREFIX}utils.ts"},
            ),
        }

        entries, total_edges = _detect_tools(graph)

        assert entries == []
        assert total_edges.eligible_edges == 0

    def test_sorted_by_source_tool_then_file(self):
        """Results are sorted by (source_tool, file, target, target_tool).

        The first two components are not a total order — one file can import
        from several other tools — so the key continues with ``target`` and
        ``target_tool``. ``test_detector_ordering_determinism.py`` pins that
        fall-through and its hash-seed independence.
        """
        graph = {
            f"{TOOLS_PREFIX}z-tool/main.ts": _graph_entry(
                imports={f"{TOOLS_PREFIX}editor/a.ts"},
            ),
            f"{TOOLS_PREFIX}alpha/main.ts": _graph_entry(
                imports={f"{TOOLS_PREFIX}editor/b.ts"},
            ),
            f"{TOOLS_PREFIX}alpha/aux.ts": _graph_entry(
                imports={f"{TOOLS_PREFIX}editor/c.ts"},
            ),
        }

        entries, total_edges = _detect_tools(graph)

        assert len(entries) == 3
        assert entries[0]["source_tool"] == "alpha"
        assert entries[1]["source_tool"] == "alpha"
        assert entries[2]["source_tool"] == "z-tool"
        assert entries[0]["file"] < entries[1]["file"]

    def test_empty_graph(self):
        """Empty graph returns no entries and zero edges."""
        entries, total_edges = detect_cross_tool_imports(
            Path("/project"), {}, TOOLS_PREFIX
        )
        assert entries == []
        assert total_edges.eligible_edges == 0

    def test_accepts_relative_graph_keys_with_absolute_tools_prefix(self, tmp_path):
        """Relative graph keys still match absolute tools prefixes."""
        tools_prefix = str(tmp_path / "src" / "tools") + "/"
        graph = {
            "src/tools/editor/main.ts": _graph_entry(
                imports={"src/tools/viewer/utils.ts"},
            ),
        }
        entries, total_edges = _detect_tools(
            graph, root=tmp_path, tools_prefix=tools_prefix, rel_side_effect=lambda p: p
        )
        assert len(entries) == 1
        assert total_edges.eligible_edges == 1
        assert entries[0]["source_tool"] == "editor"
        assert entries[0]["target_tool"] == "viewer"

    def test_rejects_empty_tools_prefix(self):
        """Empty tools prefix is rejected explicitly."""
        with pytest.raises(ValueError, match="tools_prefix"):
            detect_cross_tool_imports(Path("/project"), {}, "")

    def test_multiple_cross_tool_imports_from_same_file(self):
        """A single file importing from multiple other tools creates multiple entries."""
        graph = {
            f"{TOOLS_PREFIX}editor/main.ts": _graph_entry(
                imports={
                    f"{TOOLS_PREFIX}viewer/a.ts",
                    f"{TOOLS_PREFIX}dashboard/b.ts",
                },
            ),
        }

        entries, total_edges = _detect_tools(graph)

        assert len(entries) == 2
        assert total_edges.eligible_edges == 2
        target_tools = {e["target_tool"] for e in entries}
        assert target_tools == {"viewer", "dashboard"}

    def test_bidirectional_cross_tool(self):
        """Cross-tool imports in both directions are both flagged."""
        graph = {
            f"{TOOLS_PREFIX}editor/main.ts": _graph_entry(
                imports={f"{TOOLS_PREFIX}viewer/utils.ts"},
            ),
            f"{TOOLS_PREFIX}viewer/main.ts": _graph_entry(
                imports={f"{TOOLS_PREFIX}editor/helpers.ts"},
            ),
        }

        entries, total_edges = _detect_tools(graph)

        assert len(entries) == 2
        assert total_edges.eligible_edges == 2
        source_tools = {e["source_tool"] for e in entries}
        assert source_tools == {"editor", "viewer"}
