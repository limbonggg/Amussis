"""Framework files (.astro/.svelte/.vue) must contribute importer edges.

Commit 2c14f588 dropped the framework importer pass from
``ts_build_dep_graph`` while keeping its parameters and docstrings, so the
parameters became no-ops: a JavaScript module imported only from a ``.svelte``
file looked orphaned and was reported as such. These tests pin the restored
contract:

* a framework import resolved onto a ``file_list`` entry becomes an *importer*
  edge on that entry (so orphan/single-use detection sees it);
* framework files never become graph nodes and never gain ``imports``;
* ``framework_extensions=None``/``()`` returns exactly the host-language graph;
* ``framework_file_finder`` decides which framework files are read;
* one unresolvable import, one raising resolver, or one unreadable file never
  costs the file's other edges.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from amussis.engine.detectors.orphaned import (
    OrphanedDetectionOptions,
    detect_orphaned_files,
)
from amussis.languages._framework.treesitter import JS_SPEC, is_available
from amussis.languages._framework.treesitter.imports.graph import ts_build_dep_graph

pytestmark = pytest.mark.skipif(
    not is_available(),
    reason="tree_sitter_language_pack not installed (grammars come from the pack, not tree_sitter)",
)

# 10+ lines so ``detect_orphaned_files`` (which skips files under 10 LOC) would
# actually report it before the fix.
LIB_JS = """\
export const value = 1;
export function helper() {
  return value;
}
export const other = 2;
export const third = 3;
export const fourth = 4;
export const fifth = 5;
export const sixth = 6;
"""

APP_SVELTE = """\
<script>
  import { value } from './lib.js';
</script>

<p>{value}</p>
"""


def _importer_abs(root: Path, name: str) -> str:
    return str((root / name).resolve())


def test_framework_file_keeps_host_module_out_of_orphans(tmp_path, monkeypatch):
    """``app.svelte`` importing ``./lib.js`` makes ``lib.js`` imported, not orphaned."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "lib.js").write_text(LIB_JS)
    (tmp_path / "app.svelte").write_text(APP_SVELTE)

    graph = ts_build_dep_graph(
        tmp_path,
        JS_SPEC,
        ["lib.js"],
        framework_extensions=(".svelte",),
        framework_file_finder=lambda _path: ["app.svelte"],
    )

    assert graph["lib.js"]["importers"] == {_importer_abs(tmp_path, "app.svelte")}
    assert graph["lib.js"]["importer_count"] == 1

    orphans, total = detect_orphaned_files(
        tmp_path,
        graph,
        [".js"],
        OrphanedDetectionOptions(detect_frameworks=False),
    )
    assert total == 1
    assert [entry["file"] for entry in orphans] == []


def test_framework_files_never_become_graph_nodes(tmp_path, monkeypatch):
    """Only importer edges are recorded; the framework file is not a node."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "lib.js").write_text(LIB_JS)
    (tmp_path / "app.svelte").write_text(APP_SVELTE)

    graph = ts_build_dep_graph(
        tmp_path,
        JS_SPEC,
        ["lib.js"],
        framework_extensions=(".svelte",),
        framework_file_finder=lambda _path: ["app.svelte"],
    )

    assert list(graph) == ["lib.js"]
    assert not any(key.endswith(".svelte") for key in graph)
    # The edge is one-directional: the host file's imports stay untouched.
    assert graph["lib.js"]["imports"] == set()
    assert graph["lib.js"]["import_count"] == 0
    # ... and it did land, as an importer edge on the existing host node.
    assert graph["lib.js"]["importers"] == {_importer_abs(tmp_path, "app.svelte")}


def test_no_framework_extensions_returns_host_graph_unchanged(tmp_path, monkeypatch):
    """``framework_extensions=None``/``()`` pins the pre-fix graph exactly.

    A framework file sits in the fixture, so a leaked framework pass would show
    up as an extra importer or an extra node. A finder alone must not enable it
    either: the extension tuple is the gate.
    """
    monkeypatch.chdir(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.js").write_text("import { value } from './dep';\n")
    (tmp_path / "src" / "dep.js").write_text("export const value = 1;\n")
    (tmp_path / "app.svelte").write_text(APP_SVELTE.replace("./lib.js", "./src/dep"))

    expected = {
        "src/main.js": {
            "imports": {"src/dep.js"},
            "importers": set(),
            "import_count": 1,
            "importer_count": 0,
        },
        "src/dep.js": {
            "imports": set(),
            "importers": {"src/main.js"},
            "import_count": 0,
            "importer_count": 1,
        },
    }
    files = ["src/main.js", "src/dep.js"]

    assert ts_build_dep_graph(tmp_path, JS_SPEC, files) == expected
    assert (
        ts_build_dep_graph(tmp_path, JS_SPEC, files, framework_extensions=None)
        == expected
    )
    assert (
        ts_build_dep_graph(tmp_path, JS_SPEC, files, framework_extensions=())
        == expected
    )
    assert (
        ts_build_dep_graph(
            tmp_path,
            JS_SPEC,
            files,
            framework_file_finder=lambda _path: ["app.svelte"],
        )
        == expected
    )


def test_framework_file_finder_decides_which_files_are_read(tmp_path, monkeypatch):
    """The finder's result, not a directory scan, selects framework files."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "lib.js").write_text(LIB_JS)
    (tmp_path / "other-lib.js").write_text(LIB_JS)
    (tmp_path / "app.svelte").write_text(APP_SVELTE)
    (tmp_path / "ignored.svelte").write_text(
        APP_SVELTE.replace("./lib.js", "./other-lib.js")
    )

    calls: list[Path] = []

    def finder(path: Path) -> list[str]:
        calls.append(path)
        return ["app.svelte"]

    graph = ts_build_dep_graph(
        tmp_path,
        JS_SPEC,
        ["lib.js", "other-lib.js"],
        framework_extensions=(".svelte",),
        framework_file_finder=finder,
    )

    assert calls == [tmp_path]
    assert graph["lib.js"]["importer_count"] == 1
    # On disk and matching the extensions, but the finder excluded it.
    assert graph["other-lib.js"]["importer_count"] == 0


def test_framework_scan_falls_back_to_extensions_without_a_finder(
    tmp_path, monkeypatch
):
    """Without a finder, both framework files in the tree are read."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "lib.js").write_text(LIB_JS)
    (tmp_path / "other-lib.js").write_text(LIB_JS)
    (tmp_path / "app.svelte").write_text(APP_SVELTE)
    (tmp_path / "other.svelte").write_text(
        APP_SVELTE.replace("./lib.js", "./other-lib.js")
    )

    graph = ts_build_dep_graph(
        tmp_path,
        JS_SPEC,
        ["lib.js", "other-lib.js"],
        framework_extensions=(".svelte",),
    )

    assert graph["lib.js"]["importer_count"] == 1
    assert graph["other-lib.js"]["importer_count"] == 1


def test_unresolvable_imports_do_not_cost_the_files_other_edges(
    tmp_path, monkeypatch
):
    """Non-JS script blocks and external specifiers are skipped one by one."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "lib.js").write_text(LIB_JS)
    (tmp_path / "side-effect.js").write_text(LIB_JS)
    (tmp_path / "app.svelte").write_text(
        """\
<script context="module" lang="ts">
  import type { Thing } from './lib.js';
  import broken from 'some-external-pkg';
  import './missing.js';
  const lazy = import('./missing-too.js');
</script>
<script>
  export let name = 'world';
  const { value } = require('./lib.js');
  import './side-effect.js';
</script>
<style>
  .title { color: red; }
</style>
"""
    )

    graph = ts_build_dep_graph(
        tmp_path,
        JS_SPEC,
        ["lib.js", "side-effect.js"],
        framework_extensions=(".svelte",),
        framework_file_finder=lambda _path: ["app.svelte"],
    )

    importer = {_importer_abs(tmp_path, "app.svelte")}
    # One importer, not one per matching statement.
    assert graph["lib.js"]["importers"] == importer
    assert graph["lib.js"]["importer_count"] == 1
    # ``import 'x'`` (side-effect form) is a real edge, not just noise.
    assert graph["side-effect.js"]["importers"] == importer
    assert graph["side-effect.js"]["importer_count"] == 1


def test_raising_resolver_and_unreadable_file_are_isolated(tmp_path, monkeypatch):
    """One raising specifier and one unreadable file don't cost the other edges."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "lib.js").write_text(LIB_JS)
    (tmp_path / "other.js").write_text(LIB_JS)
    (tmp_path / "app.svelte").write_text(
        """\
<script>
  import { value } from './lib.js';
  import { helper } from './other.js';
</script>
"""
    )

    def resolver(import_text: str, source_file: str, scan_path: str) -> str | None:
        if import_text == "./lib.js":
            raise ValueError("framework syntax the resolver cannot model")
        return JS_SPEC.resolve_import(import_text, source_file, scan_path)

    raising_spec = dataclasses.replace(JS_SPEC, resolve_import=resolver)

    graph = ts_build_dep_graph(
        tmp_path,
        raising_spec,
        ["lib.js", "other.js"],
        framework_extensions=(".svelte",),
        # ``missing.svelte`` is unreadable; it must not abort the pass either.
        framework_file_finder=lambda _path: ["missing.svelte", "app.svelte"],
    )

    assert graph["lib.js"]["importer_count"] == 0
    assert graph["other.js"]["importers"] == {_importer_abs(tmp_path, "app.svelte")}
    assert graph["other.js"]["importer_count"] == 1
