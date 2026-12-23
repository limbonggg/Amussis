"""Tests for amussis.visualize — data preparation, tree building, aggregation, esc()."""

from __future__ import annotations

import json
import re
from types import SimpleNamespace

import pytest

from amussis.app.output.tree_text import _aggregate, _print_tree, format_tree_lines
from amussis.app.output.visualize import (
    TreeTextOptions,
    generate_tree_text,
    generate_visualization,
)
from amussis.app.output.visualize_data import (
    _build_tree,
    _collect_file_data,
)
from amussis.base.output.terminal import safe_display


class TestJsonEscaping:
    """The HTML template uses JSON.dumps().replace('</', '<\\/') to prevent
    </script> injection from file names. Verify that substitution."""

    def test_script_tag_in_filename_escaped(self):
        """A filename containing </script> should not break the HTML."""
        tree_json = json.dumps({"name": "</script><script>alert(1)</script>"})
        escaped = tree_json.replace("</", r"<\/")
        assert "</script>" not in escaped
        assert r"<\/" in escaped

    def test_normal_filename_unchanged(self):
        tree_json = json.dumps({"name": "MyComponent.tsx"})
        escaped = tree_json.replace("</", r"<\/")
        assert "MyComponent.tsx" in escaped


class TestCollectFileData:
    def test_resolves_relative_paths_against_scan_root(self, tmp_path):
        scan_root = tmp_path / "workspace"
        target = scan_root / "src" / "file.py"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("line1\nline2\n")

        lang = SimpleNamespace(
            file_finder=lambda _path: ["src/file.py"],
        )
        rows = _collect_file_data(scan_root, lang=lang)
        assert len(rows) == 1
        assert rows[0]["loc"] == 2
        assert rows[0]["abs_path"] == str(target.resolve())

    def test_lang_resolution_failures_use_best_effort_fallback(
        self, tmp_path, monkeypatch
    ):
        scan_root = tmp_path / "workspace"
        scan_root.mkdir(parents=True, exist_ok=True)

        monkeypatch.setattr(
            "amussis.languages.framework.auto_detect_lang",
            lambda _root: "python",
        )
        monkeypatch.setattr(
            "amussis.languages.framework.get_lang",
            lambda _name: (_ for _ in ()).throw(RuntimeError("plugin load failed")),
        )
        monkeypatch.setattr("amussis.languages.framework.available_langs", lambda: ["python"])

        rows = _collect_file_data(scan_root, lang=None)
        assert rows == []

    def test_unexpected_lang_resolution_error_is_not_swallowed(
        self, tmp_path, monkeypatch
    ):
        scan_root = tmp_path / "workspace"
        scan_root.mkdir(parents=True, exist_ok=True)

        monkeypatch.setattr(
            "amussis.languages.framework.auto_detect_lang",
            lambda _root: "python",
        )
        monkeypatch.setattr(
            "amussis.languages.framework.get_lang",
            lambda _name: (_ for _ in ()).throw(LookupError("unexpected resolution bug")),
        )

        with pytest.raises(LookupError):
            _collect_file_data(scan_root, lang=None)


class TestBuildTree:
    def _file(self, path, loc=100, abs_path=None):
        return {
            "path": path,
            "abs_path": abs_path or f"/project/{path}",
            "loc": loc,
        }

    def test_single_file_at_root(self):
        files = [self._file("src/foo.ts", loc=50)]
        tree = _build_tree(files, {}, {})
        assert tree["name"] == "src"
        children = tree["children"]
        assert len(children) == 1
        assert children[0]["name"] == "foo.ts"
        assert children[0]["loc"] == 50

    def test_nested_directories_created(self):
        files = [self._file("src/components/Button.tsx", loc=30)]
        tree = _build_tree(files, {}, {})
        comp_dir = tree["children"][0]
        assert comp_dir["name"] == "components"
        button = comp_dir["children"][0]
        assert button["name"] == "Button.tsx"
        assert button["loc"] == 30

    def test_multiple_files_same_directory(self):
        files = [
            self._file("src/utils/a.ts", loc=10),
            self._file("src/utils/b.ts", loc=20),
        ]
        tree = _build_tree(files, {}, {})
        utils_dir = tree["children"][0]
        assert utils_dir["name"] == "utils"
        assert len(utils_dir["children"]) == 2
        names = {c["name"] for c in utils_dir["children"]}
        assert names == {"a.ts", "b.ts"}

    def test_loc_minimum_is_1(self):
        """D3 treemap requires loc > 0."""
        files = [self._file("src/empty.ts", loc=0)]
        tree = _build_tree(files, {}, {})
        leaf = tree["children"][0]
        assert leaf["loc"] == 1

    def test_dep_graph_fan_in_fan_out(self):
        files = [self._file("src/foo.ts", abs_path="/project/src/foo.ts")]
        dep_graph = {
            "/project/src/foo.ts": {"import_count": 5, "importer_count": 3},
        }
        tree = _build_tree(files, dep_graph, {})
        leaf = tree["children"][0]
        assert leaf["fan_in"] == 3
        assert leaf["fan_out"] == 5

    def test_issues_overlay(self):
        files = [self._file("src/foo.ts")]
        issues = {
            "src/foo.ts": [
                {"status": "open", "summary": "unused import React"},
                {"status": "open", "summary": "console.log"},
                {"status": "fixed", "summary": "already fixed"},
            ],
        }
        tree = _build_tree(files, {}, issues)
        leaf = tree["children"][0]
        assert leaf["issues_total"] == 3
        assert leaf["issues_open"] == 2
        assert len(leaf["issue_summaries"]) == 2

    def test_children_converted_to_arrays(self):
        """After _build_tree, children should be lists, not dicts."""
        files = [
            self._file("src/a.ts"),
            self._file("src/dir/b.ts"),
        ]
        tree = _build_tree(files, {}, {})
        assert tree["name"] == "src"
        assert [child["name"] for child in tree["children"]] == ["a.ts", "dir"]
        assert tree["children"][1]["children"] == [
            {
                "name": "b.ts",
                "path": "src/dir/b.ts",
                "loc": 100,
                "fan_in": 0,
                "fan_out": 0,
                "issues_total": 0,
                "issues_open": 0,
                "issue_summaries": [],
            }
        ]

    def test_empty_directories_pruned(self):
        """Directories with no files (no loc) and no children should be pruned."""
        files = [self._file("src/a/b/c.ts", loc=10)]
        tree = _build_tree(files, {}, {})

        def count_empty(node):
            count = 0
            for child in node.get("children", []):
                if "loc" not in child and not child.get("children"):
                    count += 1
                count += count_empty(child)
            return count

        assert count_empty(tree) == 0

    def test_non_src_prefix_kept(self):
        """Files not under src/ should still appear in tree."""
        files = [self._file("lib/helper.ts", loc=25)]
        tree = _build_tree(files, {}, {})
        assert any(c["name"] == "lib" for c in tree["children"])

    def test_scan_path_prefix_is_stripped_from_children(self, tmp_path, monkeypatch):
        """Scanning a subdirectory must not nest it under its own root."""
        monkeypatch.setenv("AMUSSIS_ROOT", str(tmp_path))
        files = [
            self._file("pkg/a.py", abs_path=str(tmp_path / "pkg" / "a.py")),
            self._file("pkg/sub/b.py", abs_path=str(tmp_path / "pkg" / "sub" / "b.py")),
        ]
        tree = _build_tree(files, {}, {}, tmp_path / "pkg")
        assert tree["name"] == "pkg"
        assert [c["name"] for c in tree["children"]] == ["a.py", "sub"]

    def test_multi_segment_scan_path_prefix_is_stripped(self, tmp_path, monkeypatch):
        monkeypatch.setenv("AMUSSIS_ROOT", str(tmp_path))
        files = [
            self._file(
                "src/pkg/mod/a.py", abs_path=str(tmp_path / "src/pkg/mod/a.py")
            )
        ]
        tree = _build_tree(files, {}, {}, tmp_path / "src" / "pkg")
        assert tree["name"] == "pkg"
        assert [c["name"] for c in tree["children"]] == ["mod"]

    def test_root_scan_keeps_the_virtual_src_root(self, tmp_path, monkeypatch):
        """A root scan is unchanged: ``src`` is still dropped as the virtual root."""
        monkeypatch.setenv("AMUSSIS_ROOT", str(tmp_path))
        files = [self._file("src/a.py", abs_path=str(tmp_path / "src/a.py"))]
        tree = _build_tree(files, {}, {}, tmp_path)
        assert tree["name"] == tmp_path.name
        assert [c["name"] for c in tree["children"]] == ["a.py"]

    def test_scan_path_matching_the_whole_file_path_does_not_crash(
        self, tmp_path, monkeypatch
    ):
        """A file scan target is its own prefix; stripping it would empty the parts."""
        monkeypatch.setenv("AMUSSIS_ROOT", str(tmp_path))
        files = [self._file("pkg/a.py", abs_path=str(tmp_path / "pkg" / "a.py"))]
        tree = _build_tree(files, {}, {}, tmp_path / "pkg" / "a.py")
        assert tree["name"] == "a.py"
        assert tree["children"][0]["name"] == "pkg"


class TestTreeRootRendering:
    """End-to-end: the rendered root must not repeat the scan directory."""

    def _project(self, tmp_path):
        pkg = tmp_path / "pkg"
        (pkg / "sub").mkdir(parents=True)
        (pkg / "a.py").write_text("x = 1\ny = 2\n")
        (pkg / "sub" / "b.py").write_text("z = 3\n")
        return pkg

    def test_tree_text_shows_one_pkg_level(self, tmp_path, monkeypatch):
        monkeypatch.setenv("AMUSSIS_ROOT", str(tmp_path))
        pkg = self._project(tmp_path)
        text = generate_tree_text(pkg, options=TreeTextOptions(max_depth=2))
        lines = text.splitlines()
        assert lines[0].startswith("pkg/")
        assert sum(1 for line in lines if line.strip().startswith("pkg/")) == 1

    def test_tree_text_at_the_root_is_unchanged(self, tmp_path, monkeypatch):
        monkeypatch.setenv("AMUSSIS_ROOT", str(tmp_path))
        self._project(tmp_path)
        text = generate_tree_text(tmp_path, options=TreeTextOptions(max_depth=2))
        lines = text.splitlines()
        assert lines[0].startswith(f"{tmp_path.name}/")
        assert sum(1 for line in lines if line.strip().startswith("pkg/")) == 1

    def test_visualization_shares_the_scan_prefix_strip(self, tmp_path, monkeypatch):
        monkeypatch.setenv("AMUSSIS_ROOT", str(tmp_path))
        pkg = self._project(tmp_path)
        html, result = generate_visualization(pkg, state={}, output=None, lang=None)
        assert result.ok is True
        match = re.search(r"^const data = (.*);$", html, re.MULTILINE)
        assert match is not None
        data = json.loads(match.group(1))
        assert data["name"] == "pkg"
        assert sorted(c["name"] for c in data["children"]) == ["a.py", "sub"]


class TestAggregate:
    def test_leaf_node(self):
        leaf = {
            "name": "foo.ts",
            "loc": 100,
            "issues_open": 3,
            "fan_in": 2,
            "fan_out": 5,
        }
        agg = _aggregate(leaf)
        assert agg["files"] == 1
        assert agg["loc"] == 100
        assert agg["issues"] == 3
        assert agg["max_coupling"] == 7

    def test_directory_sums_children(self):
        tree = {
            "name": "dir",
            "children": [
                {
                    "name": "a.ts",
                    "loc": 50,
                    "issues_open": 1,
                    "fan_in": 0,
                    "fan_out": 0,
                },
                {
                    "name": "b.ts",
                    "loc": 30,
                    "issues_open": 2,
                    "fan_in": 3,
                    "fan_out": 4,
                },
            ],
        }
        agg = _aggregate(tree)
        assert agg["files"] == 2
        assert agg["loc"] == 80
        assert agg["issues"] == 3
        assert agg["max_coupling"] == 7

    def test_nested_directory_aggregation(self):
        tree = {
            "name": "root",
            "children": [
                {
                    "name": "sub",
                    "children": [
                        {
                            "name": "x.ts",
                            "loc": 10,
                            "issues_open": 0,
                            "fan_in": 0,
                            "fan_out": 0,
                        },
                        {
                            "name": "y.ts",
                            "loc": 20,
                            "issues_open": 1,
                            "fan_in": 1,
                            "fan_out": 1,
                        },
                    ],
                },
                {
                    "name": "z.ts",
                    "loc": 30,
                    "issues_open": 0,
                    "fan_in": 5,
                    "fan_out": 5,
                },
            ],
        }
        agg = _aggregate(tree)
        assert agg["files"] == 3
        assert agg["loc"] == 60
        assert agg["issues"] == 1
        assert agg["max_coupling"] == 10

    def test_empty_directory(self):
        tree = {"name": "empty", "children": []}
        agg = _aggregate(tree)
        assert agg["files"] == 0
        assert agg["loc"] == 0
        assert agg["issues"] == 0


class TestPrintTree:
    def test_leaf_file_output(self):
        node = {
            "name": "foo.ts",
            "loc": 150,
            "issues_open": 2,
            "fan_in": 0,
            "fan_out": 0,
            "issue_summaries": [],
        }
        lines = []
        _print_tree(node, 0, 2, 0, "loc", False, lines)
        assert len(lines) == 1
        assert "foo.ts" in lines[0]
        assert "150 LOC" in lines[0]

    def test_leaf_with_issues_shows_warning(self):
        node = {
            "name": "bar.ts",
            "loc": 50,
            "issues_open": 3,
            "fan_in": 0,
            "fan_out": 0,
            "issue_summaries": [],
        }
        lines = []
        _print_tree(node, 0, 2, 0, "loc", False, lines)
        assert "3" in lines[0]

    def test_leaf_with_high_coupling_shows_coupling(self):
        node = {
            "name": "hub.ts",
            "loc": 100,
            "issues_open": 0,
            "fan_in": 8,
            "fan_out": 5,
            "issue_summaries": [],
        }
        lines = []
        _print_tree(node, 0, 2, 0, "loc", False, lines)
        assert "c:13" in lines[0]

    def test_leaf_below_min_loc_hidden(self):
        node = {
            "name": "tiny.ts",
            "loc": 5,
            "issues_open": 0,
            "fan_in": 0,
            "fan_out": 0,
            "issue_summaries": [],
        }
        lines = []
        _print_tree(node, 0, 2, 10, "loc", False, lines)
        assert lines == []

    def test_directory_shows_aggregate(self):
        tree = {
            "name": "components",
            "children": [
                {
                    "name": "A.tsx",
                    "loc": 100,
                    "issues_open": 1,
                    "fan_in": 0,
                    "fan_out": 0,
                    "issue_summaries": [],
                },
                {
                    "name": "B.tsx",
                    "loc": 200,
                    "issues_open": 0,
                    "fan_in": 0,
                    "fan_out": 0,
                    "issue_summaries": [],
                },
            ],
        }
        lines = []
        _print_tree(tree, 0, 2, 0, "loc", False, lines)
        assert "components/" in lines[0]
        assert "2 files" in lines[0]
        assert "300 LOC" in lines[0]
        assert lines[0] == "components/  (2 files, 300 LOC, 1 issue)"

    def test_depth_limit_stops_recursion(self):
        tree = {
            "name": "root",
            "children": [
                {
                    "name": "sub",
                    "children": [
                        {
                            "name": "deep.ts",
                            "loc": 10,
                            "issues_open": 0,
                            "fan_in": 0,
                            "fan_out": 0,
                            "issue_summaries": [],
                        },
                    ],
                },
            ],
        }
        lines = []
        _print_tree(tree, 0, 0, 0, "loc", False, lines)
        assert len(lines) == 1
        assert "root/" in lines[0]

    def test_indentation_increases_with_depth(self):
        tree = {
            "name": "root",
            "children": [
                {
                    "name": "leaf.ts",
                    "loc": 10,
                    "issues_open": 0,
                    "fan_in": 0,
                    "fan_out": 0,
                    "issue_summaries": [],
                },
            ],
        }
        lines = []
        _print_tree(tree, 0, 3, 0, "loc", False, lines)
        assert lines[0].startswith("root/")
        assert lines[1].startswith("  ")

    def test_detail_mode_shows_issue_summaries(self):
        node = {
            "name": "bad.ts",
            "loc": 50,
            "issues_open": 2,
            "fan_in": 0,
            "fan_out": 0,
            "issue_summaries": ["unused import X", "console.log found"],
        }
        lines = []
        _print_tree(node, 0, 2, 0, "loc", True, lines)
        assert len(lines) == 3
        assert "unused import X" in lines[1]
        assert "console.log found" in lines[2]

    def test_detail_mode_off_hides_summaries(self):
        node = {
            "name": "bad.ts",
            "loc": 50,
            "issues_open": 2,
            "fan_in": 0,
            "fan_out": 0,
            "issue_summaries": ["unused import X"],
        }
        lines = []
        _print_tree(node, 0, 2, 0, "loc", False, lines)
        assert len(lines) == 1

    def test_sort_by_issues(self):
        tree = {
            "name": "root",
            "children": [
                {
                    "name": "clean.ts",
                    "loc": 200,
                    "issues_open": 0,
                    "fan_in": 0,
                    "fan_out": 0,
                    "issue_summaries": [],
                },
                {
                    "name": "messy.ts",
                    "loc": 50,
                    "issues_open": 5,
                    "fan_in": 0,
                    "fan_out": 0,
                    "issue_summaries": [],
                },
            ],
        }
        lines = []
        _print_tree(tree, 0, 2, 0, "issues", False, lines)
        child_lines = [
            line for line in lines if "ts" in line and "/" not in line.split("(")[0]
        ]
        assert "messy.ts" in child_lines[0]

    def test_sort_by_loc_default(self):
        tree = {
            "name": "root",
            "children": [
                {
                    "name": "small.ts",
                    "loc": 10,
                    "issues_open": 0,
                    "fan_in": 0,
                    "fan_out": 0,
                    "issue_summaries": [],
                },
                {
                    "name": "big.ts",
                    "loc": 500,
                    "issues_open": 0,
                    "fan_in": 0,
                    "fan_out": 0,
                    "issue_summaries": [],
                },
            ],
        }
        lines = []
        _print_tree(tree, 0, 2, 0, "loc", False, lines)
        child_lines = [
            line for line in lines if ".ts" in line and "/" not in line.split("(")[0]
        ]
        assert "big.ts" in child_lines[0]

    def test_sort_by_coupling(self):
        tree = {
            "name": "root",
            "children": [
                {
                    "name": "isolated.ts",
                    "loc": 100,
                    "issues_open": 0,
                    "fan_in": 0,
                    "fan_out": 0,
                    "issue_summaries": [],
                },
                {
                    "name": "coupled.ts",
                    "loc": 100,
                    "issues_open": 0,
                    "fan_in": 10,
                    "fan_out": 10,
                    "issue_summaries": [],
                },
            ],
        }
        lines = []
        _print_tree(tree, 0, 2, 0, "coupling", False, lines)
        child_lines = [
            line for line in lines if ".ts" in line and "/" not in line.split("(")[0]
        ]
        assert "coupled.ts" in child_lines[0]

    def test_low_coupling_not_shown(self):
        """Coupling <= 10 should not be displayed."""
        node = {
            "name": "ok.ts",
            "loc": 50,
            "issues_open": 0,
            "fan_in": 3,
            "fan_out": 5,
            "issue_summaries": [],
        }
        lines = []
        _print_tree(node, 0, 2, 0, "loc", False, lines)
        assert "c:" not in lines[0]

    def test_directory_below_min_loc_hidden(self):
        tree = {
            "name": "tiny_dir",
            "children": [
                {
                    "name": "a.ts",
                    "loc": 3,
                    "issues_open": 0,
                    "fan_in": 0,
                    "fan_out": 0,
                    "issue_summaries": [],
                },
            ],
        }
        lines = []
        _print_tree(tree, 0, 2, 100, "loc", False, lines)
        assert lines == []


def test_tree_text_sanitizes_repository_controlled_names_and_summaries() -> None:
    """A hostile filename or summary cannot inject controls or forged lines."""
    hostile_dir = "pkg\x1b[2J\x07\u202e"
    hostile_file = "evil\x1b[1;31m\r\n.py"
    hostile_summary = (
        "unused\x1b]0;owned\x07\u202e\n"
        "  pkg/  (99 files, 1 LOC, 0 issues)"
    )
    tree = {
        "name": "root",
        "children": [
            {
                "name": hostile_dir,
                "children": [
                    {
                        "name": hostile_file,
                        "loc": 10,
                        "issues_open": 1,
                        "fan_in": 0,
                        "fan_out": 0,
                        "issue_summaries": [hostile_summary],
                    }
                ],
            }
        ],
    }

    lines = format_tree_lines(
        tree, max_depth=3, min_loc=0, sort_by="loc", detail=True
    )

    rendered = "\n".join(lines)
    for control in ("\x1b", "\x07", "\u202e", "\r"):
        assert control not in rendered
    assert len(lines) == 4
    assert lines[0] == "root/  (1 file, 10 LOC, 1 issue)"
    assert lines[1] == (
        f"  {safe_display(hostile_dir, limit=0)}/  (1 file, 10 LOC, 1 issue)"
    )
    assert lines[2] == f"    {safe_display(hostile_file, limit=0)}  (10 LOC, ⚠1)"
    assert lines[3] == f"      → {safe_display(hostile_summary, limit=0)}"


