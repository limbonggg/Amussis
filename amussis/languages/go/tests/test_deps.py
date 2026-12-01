"""Regression tests for the Go dependency graph builder."""

from __future__ import annotations

from pathlib import Path

from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.engine.detectors.orphaned import (
    OrphanedDetectionOptions,
    detect_orphaned_files,
)
from amussis.languages.go.detectors.deps import (
    build_dep_graph,
    extract_go_imports,
)

def _write(tmp_path: Path, relpath: str, content: str) -> None:
    target = tmp_path / relpath
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)

_GO_MOD = "module example.com/app\n\ngo 1.22\n"

def test_build_dep_graph_resolves_intra_module_package_imports(tmp_path):
    _write(tmp_path, "go.mod", _GO_MOD)
    _write(
        tmp_path,
        "main.go",
        'package main\n\nimport (\n\t"fmt"\n\n\t"example.com/app/core"\n)\n\n'
        "func main() {\n\tcore.Run()\n}\n",
    )
    _write(
        tmp_path,
        "core/engine.go",
        "package core\n\n// Engine of the app.\n\nfunc Run() {\n\treturn\n}\n\n",
    )
    _write(
        tmp_path,
        "core/util.go",
        "package core\n\n// Utilities.\n\nfunc Help() {\n\treturn\n}\n\n",
    )

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        graph = build_dep_graph(tmp_path)

    main_key = str(tmp_path / "main.go")
    engine_key = str(tmp_path / "core/engine.go")
    util_key = str(tmp_path / "core/util.go")
    assert set(graph) == {main_key, engine_key, util_key}
    assert graph[main_key]["imports"] == {engine_key, util_key}
    assert graph[main_key]["import_count"] == 2
    assert graph[engine_key]["importers"] == {main_key}
    assert graph[engine_key]["importer_count"] == 1
    assert graph[util_key]["importer_count"] == 1

def test_build_dep_graph_skips_stdlib_external_and_cgo(tmp_path):
    _write(tmp_path, "go.mod", _GO_MOD)
    _write(
        tmp_path,
        "app.go",
        "package app\n\nimport (\n\t\"C\"\n\t\"fmt\"\n\t\"unsafe\"\n\n\t"
        '"github.com/external/pkg"\n)\n\nfunc Run() {\n\tfmt.Println("hi")\n}\n\n'
        "// var _ = unsafe.Pointer(nil)\n",
    )

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        graph = build_dep_graph(tmp_path)

    app_key = str(tmp_path / "app.go")
    assert graph[app_key]["imports"] == set()
    assert graph[app_key]["importer_count"] == 0

def test_build_dep_graph_grouped_imports_aliases_and_comments(tmp_path):
    _write(tmp_path, "go.mod", _GO_MOD)
    _write(tmp_path, "app.go", "package app\n")
    _write(tmp_path, "core/engine.go", "package core\n")
    _write(tmp_path, "blank/doc.go", "package blank\n")
    _write(tmp_path, "dot/dot.go", "package dot\n")
    _write(
        tmp_path,
        "cmd/tool/main.go",
        "package main\n\nimport (\n\taliased \"example.com/app/core\"\n"
        '\t_ "example.com/app/blank"\n\t. "example.com/app/dot"\n\n'
        '\tfmt2 "fmt"\n\n\t// import "example.com/app/ghost"\n'
        '\t/* import "example.com/app/ghost2" */\n)\n\nfunc main() {}\n',
    )

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        graph = build_dep_graph(tmp_path)

    tool_key = str(tmp_path / "cmd/tool/main.go")
    imports = graph[tool_key]["imports"]
    assert imports == {
        str(tmp_path / "core/engine.go"),
        str(tmp_path / "blank/doc.go"),
        str(tmp_path / "dot/dot.go"),
    }
    assert graph[str(tmp_path / "app.go")]["importer_count"] == 0

def test_build_dep_graph_single_import_with_alias(tmp_path):
    _write(tmp_path, "go.mod", _GO_MOD)
    _write(tmp_path, "app.go", "package app\n")
    _write(tmp_path, "core/engine.go", "package core\n")
    _write(
        tmp_path,
        "cmd/tool/main.go",
        'package main\n\nimport aliased "example.com/app/core"\n\n'
        "func main() {\n\taliased.Run()\n}\n",
    )

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        graph = build_dep_graph(tmp_path)

    assert graph[str(tmp_path / "cmd/tool/main.go")]["imports"] == {
        str(tmp_path / "core/engine.go")
    }

def test_build_dep_graph_resolves_root_package_import(tmp_path):
    _write(tmp_path, "go.mod", _GO_MOD)
    _write(
        tmp_path,
        "app.go",
        "package app\n\n// Root package of the module.\n\nfunc Run() {\n\treturn\n}\n\n",
    )
    _write(
        tmp_path,
        "cmd/tool/main.go",
        'package main\n\nimport "example.com/app"\n\nfunc main() {\n\tapp.Run()\n}\n',
    )

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        graph = build_dep_graph(tmp_path)

    assert graph[str(tmp_path / "cmd/tool/main.go")]["imports"] == {
        str(tmp_path / "app.go")
    }
    assert graph[str(tmp_path / "app.go")]["importers"] == {
        str(tmp_path / "cmd/tool/main.go")
    }

def test_build_dep_graph_no_go_mod_returns_empty(tmp_path):
    _write(tmp_path, "app.go", "package app\n\n// No module declared here.\n\n"
           "func Run() {\n\treturn\n}\n\n")

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        graph = build_dep_graph(tmp_path)

    assert graph == {}

def test_build_dep_graph_internal_test_file_edges_and_self_skip(tmp_path):
    _write(tmp_path, "go.mod", _GO_MOD)
    _write(tmp_path, "core/engine.go", "package core\n")
    _write(tmp_path, "core/util.go", "package core\n")
    _write(
        tmp_path,
        "core/engine_test.go",
        'package core\n\nimport "example.com/app/core"\n\n'
        "func TestEngine() {\n\tRun()\n}\n",
    )

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        graph = build_dep_graph(tmp_path)

    test_key = str(tmp_path / "core/engine_test.go")
    imports = graph[test_key]["imports"]
    assert str(tmp_path / "core/engine.go") in imports
    assert str(tmp_path / "core/util.go") in imports
    assert test_key not in imports

def test_build_dep_graph_marks_build_roots_as_entry_points(tmp_path):
    _write(tmp_path, "go.mod", _GO_MOD)
    _write(tmp_path, "main.go", "package main\n\nfunc main() {}\n")
    _write(tmp_path, "core/engine.go", "package core\n")
    _write(tmp_path, "core/engine_test.go", "package core\n\nfunc TestEngine() {}\n")

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        graph = build_dep_graph(tmp_path)

    assert graph[str(tmp_path / "main.go")]["is_entry_point"] is True
    assert graph[str(tmp_path / "core/engine_test.go")]["is_entry_point"] is True
    assert "is_entry_point" not in graph[str(tmp_path / "core/engine.go")]

def test_orphaned_detection_uses_go_graph_contract(tmp_path):
    _write(tmp_path, "go.mod", _GO_MOD)
    _write(
        tmp_path,
        "main.go",
        'package main\n\nimport (\n\t"fmt"\n\n\t"example.com/app/core"\n)\n\n'
        "func main() {\n\tfmt.Println(core.Run())\n}\n\n// more lines\n// below\n",
    )
    _write(
        tmp_path,
        "core/engine.go",
        "package core\n\n// Engine of the app.\n\nfunc Run() string {\n"
        '\treturn "ok"\n}\n\n// more\n// lines\n// here\n',
    )
    _write(
        tmp_path,
        "core/util.go",
        "package core\n\n// Utilities.\n\nfunc Help() {\n\treturn\n}\n\n"
        "// more\n// lines\n// here\n",
    )
    _write(
        tmp_path,
        "core/helpers_test.go",
        "package core\n\n// Same-package helper\n// that no test file imports.\n\n"
        "func seed() int {\n\treturn 1\n}\n\n// more\n// lines\n// here\n",
    )
    _write(
        tmp_path,
        "helpers/unused.go",
        "package helpers\n\n// Nothing imports this package.\n\n"
        'func Dead() string {\n\treturn "dead"\n}\n\n// more\n// lines\n// here\n',
    )

    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        graph = build_dep_graph(tmp_path)
        entries, _ = detect_orphaned_files(
            tmp_path,
            graph,
            extensions=[".go"],
            options=OrphanedDetectionOptions(
                extra_entry_patterns=[],
                extra_barrel_names=set(),
            ),
        )

    flagged = {entry["file"] for entry in entries}
    assert flagged == {str(tmp_path / "helpers/unused.go")}

def test_extract_go_imports_forms_and_noise():
    content = (
        "// import \"example.com/app/ghost\"\n"
        "package app\n\n"
        "import \"example.com/app/one\"\n"
        "import aliased \"example.com/app/two\"\n"
        "import (\n"
        "\t_ \"example.com/app/three\"\n"
        "\t. \"example.com/app/four\" // side note\n"
        "\t/* import \"example.com/app/ghost2\" */\n"
        ")\n"
        'const s = "import \\"example.com/app/ghost3\\""\n'
        "const r = `import \"example.com/app/ghost4\"`\n"
    )
    assert extract_go_imports(content) == [
        "example.com/app/one",
        "example.com/app/two",
        "example.com/app/three",
        "example.com/app/four",
    ]
