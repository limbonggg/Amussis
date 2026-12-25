"""Tests for amussis.engine.detectors.test_coverage — test coverage gap detection."""

from __future__ import annotations

import math

import pytest

from amussis.base.discovery.file_paths import rel_to_project
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.engine.detectors.test_coverage.mapping import (
    analyze_test_quality,
    build_test_import_index,
    get_test_files_for_prod,
    import_based_mapping,
    transitive_coverage,
)
from amussis.engine.detectors.test_coverage.mapping.core import (
    _map_test_to_source,
    _strip_test_markers,
)
from amussis.engine.detectors.test_coverage.mapping.imports import (
    _infer_lang_name,
    _parse_test_imports,
)
from amussis.engine.detectors.test_coverage.detector import detect_test_coverage
from amussis.engine.detectors.test_coverage.io import (
    clear_coverage_read_warning_cache_for_tests,
    coverage_read_scope,
)
from amussis.engine.detectors.test_coverage.metrics import _file_loc
from amussis.engine.contracts.zones import FileZoneMap, Zone, ZoneRule


def _make_zone_map(file_list: list[str]) -> FileZoneMap:
    """Build a minimal FileZoneMap with standard test-detection rules.

    ``rel_fn=rel_to_project`` mirrors production
    (``engine/scan.py::_build_zone_map``): zone rules match
    project-relative, ``/``-separated paths, so classifying on raw absolute
    paths would make every ``/tests/``-style rule miss on Windows.
    """
    rules = [
        ZoneRule(Zone.TEST, ["test_", ".test.", ".spec.", "/tests/", "/__tests__/"])
    ]
    return FileZoneMap(file_list, rules, rel_fn=rel_to_project)


def _write_file(tmp_path, relpath: str, content: str = "") -> str:
    """Write a file under tmp_path and return its absolute path."""
    p = tmp_path / relpath
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content)
    return str(p)


@pytest.fixture(autouse=True)
def _reset_read_warning_cache():
    clear_coverage_read_warning_cache_for_tests()
    yield
    clear_coverage_read_warning_cache_for_tests()


class TestStripTestMarkers:
    def test_python_test_prefix(self):
        assert _strip_test_markers("test_utils.py", "python") == "utils.py"

    def test_python_test_suffix(self):
        assert _strip_test_markers("utils_test.py", "python") == "utils.py"

    def test_python_no_marker(self):
        assert _strip_test_markers("utils.py", "python") is None

    def test_typescript_test_marker(self):
        assert _strip_test_markers("utils.test.ts", "typescript") == "utils.ts"

    def test_typescript_spec_tsx(self):
        assert _strip_test_markers("utils.spec.tsx", "typescript") == "utils.tsx"

    def test_typescript_no_marker(self):
        assert _strip_test_markers("utils.ts", "typescript") is None

    def test_typescript_spec_ts(self):
        assert _strip_test_markers("helpers.spec.ts", "typescript") == "helpers.ts"

    def test_python_test_prefix_nested(self):
        assert _strip_test_markers("test_deep_module.py", "python") == "deep_module.py"

    def test_go_test_suffix(self):
        assert _strip_test_markers("utils_test.go", "go") == "utils.go"

    def test_go_no_marker(self):
        assert _strip_test_markers("utils.go", "go") is None


class TestInferLangName:
    def test_prefers_language_with_matching_extensions(self):
        result = _infer_lang_name({"tests/test_utils.py"}, {"src/utils.py"})
        assert result == "python"

    def test_detects_rust_from_rs_files(self):
        result = _infer_lang_name({"tests/http.rs"}, {"src/lib.rs"})
        assert result == "rust"

    def test_returns_none_when_no_languages_available(self, monkeypatch):
        monkeypatch.setattr("amussis.languages.available_langs", lambda: [])
        result = _infer_lang_name(set(), set())
        assert result is None

    def test_returns_none_when_paths_have_no_known_extensions(self):
        result = _infer_lang_name({"docs/test_notes.txt"}, {"docs/notes.txt"})
        assert result is None


class TestMapTestToSource:
    def test_python_test_prefix_same_dir(self):
        prod_set = {"src/utils.py"}
        result = _map_test_to_source("src/test_utils.py", prod_set, "python")
        assert result == "src/utils.py"

    def test_python_test_prefix_parent_dir(self):
        prod_set = {"src/utils.py"}
        result = _map_test_to_source("src/tests/test_utils.py", prod_set, "python")
        assert result == "src/utils.py"

    def test_python_test_suffix(self):
        prod_set = {"src/utils.py"}
        result = _map_test_to_source("src/utils_test.py", prod_set, "python")
        assert result == "src/utils.py"

    def test_typescript_test_marker(self):
        prod_set = {"src/utils.ts"}
        result = _map_test_to_source("src/utils.test.ts", prod_set, "typescript")
        assert result == "src/utils.ts"

    def test_typescript_spec_marker(self):
        prod_set = {"src/utils.tsx"}
        result = _map_test_to_source("src/utils.spec.tsx", prod_set, "typescript")
        assert result == "src/utils.tsx"

    def test_typescript_tests_dir(self):
        prod_set = {"src/utils.ts"}
        result = _map_test_to_source("src/__tests__/utils.ts", prod_set, "typescript")
        assert result == "src/utils.ts"

    def test_no_match_returns_none(self):
        prod_set = {"src/other.py"}
        result = _map_test_to_source("src/test_utils.py", prod_set, "python")
        assert result is None

    def test_no_match_typescript(self):
        prod_set = {"src/other.ts"}
        result = _map_test_to_source("src/utils.test.ts", prod_set, "typescript")
        assert result is None


class TestFileLoc:
    def test_counts_lines(self, tmp_path):
        path = _write_file(tmp_path, "sample.py", "line1\nline2\nline3\n")
        assert _file_loc(path) == 3

    def test_empty_file(self, tmp_path):
        path = _write_file(tmp_path, "empty.py", "")
        assert _file_loc(path) == 0

    def test_nonexistent_file(self):
        assert _file_loc("/nonexistent/path/file.py") == 0

    def test_single_line_no_newline(self, tmp_path):
        path = _write_file(tmp_path, "one.py", "hello")
        assert _file_loc(path) == 1


class TestImportBasedMapping:
    def test_test_imports_production(self):
        graph = {
            "tests/test_foo.py": {"imports": {"src/foo.py", "src/bar.py"}},
        }
        test_files = {"tests/test_foo.py"}
        production_files = {"src/foo.py", "src/bar.py", "src/baz.py"}
        result = import_based_mapping(graph, test_files, production_files)
        assert result == {"src/foo.py", "src/bar.py"}

    def test_test_imports_non_production_excluded(self):
        graph = {
            "tests/test_foo.py": {"imports": {"external_lib"}},
        }
        test_files = {"tests/test_foo.py"}
        production_files = {"src/foo.py"}
        result = import_based_mapping(graph, test_files, production_files)
        assert result == set()

    def test_test_not_in_graph_skipped(self):
        graph = {}
        test_files = {"tests/test_foo.py"}
        production_files = {"src/foo.py"}
        result = import_based_mapping(graph, test_files, production_files)
        assert result == set()

    def test_external_test_file_parsed(self, tmp_path):
        """External test files not in graph are parsed from source.

        _import_based_mapping builds prod_by_module from absolute paths, so
        the test import must reference the last component of the production
        module name (basename without extension) which is also indexed.
        """
        prod_file = _write_file(tmp_path, "src/utils.py", "# production code\n" * 15)
        test_file = _write_file(
            tmp_path,
            "external_tests/test_utils.py",
            "import utils\n\ndef test_it():\n    assert True\n",
        )
        graph = {}
        test_files = {test_file}
        production_files = {prod_file}
        result = import_based_mapping(graph, test_files, production_files)
        assert prod_file in result

    def test_multiple_test_files(self):
        graph = {
            "tests/test_a.py": {"imports": {"src/a.py"}},
            "tests/test_b.py": {"imports": {"src/b.py"}},
        }
        test_files = {"tests/test_a.py", "tests/test_b.py"}
        production_files = {"src/a.py", "src/b.py", "src/c.py"}
        result = import_based_mapping(graph, test_files, production_files)
        assert result == {"src/a.py", "src/b.py"}

    def test_typescript_parses_dynamic_imports_even_when_graph_entry_exists(self, tmp_path):
        prod_file = _write_file(tmp_path, "src/utils.ts", "export const x = 1;\n")
        test_file = _write_file(
            tmp_path,
            "src/utils.test.ts",
            (
                'test("loads", async () => {\n'
                "  await import('./utils');\n"
                "  expect(true).toBe(true);\n"
                "});\n"
            ),
        )
        graph = {
            test_file: {"imports": set()},
            prod_file: {"imports": set(), "importer_count": 0},
        }
        result = import_based_mapping(graph, {test_file}, {prod_file}, "typescript")
        assert prod_file in result

    def test_python_package_reexport_import_marks_canonical_module_directly_tested(
        self,
        tmp_path,
    ):
        package_init = _write_file(tmp_path, "pkg/geometry/__init__.py", (
            "from __future__ import annotations\n"
            "from . import geojson\n"
            "for _name, _value in geojson.__dict__.items():\n"
            "    if not _name.startswith('__'):\n"
            "        globals()[_name] = _value\n"
            "__all__ = ['geojson', 'point_in_geojson']\n"
            "def __getattr__(name):\n"
            "    return getattr(geojson, name)\n"
        ))
        canonical = _write_file(
            tmp_path,
            "pkg/geometry/geojson.py",
            "def point_in_geojson(payload):\n    return bool(payload)\n",
        )
        test_file = _write_file(tmp_path, "tests/test_point_in_geojson.py", (
            "from pkg import geometry\n\n"
            "def test_point_in_geojson():\n"
            "    assert geometry.point_in_geojson({'type': 'Point'}) is True\n"
        ))
        graph = {test_file: {"imports": set()}}
        production_files = {package_init, canonical}

        with runtime_scope(RuntimeContext(project_root=tmp_path)):
            directly_tested = import_based_mapping(
                graph,
                {test_file},
                production_files,
                "python",
            )
            parsed_imports = build_test_import_index(
                {test_file},
                production_files,
                "python",
            )
            related = get_test_files_for_prod(
                canonical,
                {test_file},
                graph,
                "python",
                parsed_imports_by_test=parsed_imports,
            )

        assert package_init in directly_tested
        assert canonical in directly_tested
        assert test_file in related

    def test_python_identity_alias_import_marks_canonical_module_directly_tested(
        self,
        tmp_path,
    ):
        alias_file = _write_file(tmp_path, "vendor_core/app/tasks/intermod_result_mapping.py", (
            "from __future__ import annotations\n"
            "import sys\n"
            "from importlib import import_module\n"
            "sys.modules[__name__] = import_module(\n"
            "    'vendor_core.app.tasks.intermod.result_mapping'\n"
            ")\n"
        ))
        canonical = _write_file(
            tmp_path,
            "vendor_core/app/tasks/intermod/result_mapping.py",
            "def normalize(payload):\n    return dict(payload)\n",
        )
        test_file = _write_file(tmp_path, "vendor_core/tests/tasks/test_intermod_result_mapping_direct.py", (
            "from vendor_core.app.tasks import intermod_result_mapping\n\n"
            "def test_normalize():\n"
            "    assert intermod_result_mapping.normalize({'ok': True}) == {'ok': True}\n"
        ))
        graph = {test_file: {"imports": set()}}
        production_files = {alias_file, canonical}

        with runtime_scope(RuntimeContext(project_root=tmp_path)):
            directly_tested = import_based_mapping(
                graph,
                {test_file},
                production_files,
                "python",
            )
            parsed_imports = build_test_import_index(
                {test_file},
                production_files,
                "python",
            )
            related = get_test_files_for_prod(
                canonical,
                {test_file},
                graph,
                "python",
                parsed_imports_by_test=parsed_imports,
            )

        assert alias_file in directly_tested
        assert canonical in directly_tested
        assert test_file in related


class TestInlineRustCoverage:
    def test_detect_test_coverage_counts_inline_rust_tests_without_test_files(
        self, tmp_path
    ):
        source = _write_file(
            tmp_path,
            "src/lib.rs",
            (
                "pub fn add(a: i32, b: i32) -> i32 {\n"
                "    let total = a + b;\n"
                "    if total > 10 {\n"
                "        return total;\n"
                "    }\n"
                "    total\n"
                "}\n"
                "\n"
                "#[cfg(test)]\n"
                "mod tests {\n"
                "    #[test]\n"
                "    fn it_adds() {\n"
                "        assert_eq!(4, 2 + 2);\n"
                "    }\n"
                "}\n"
            ),
        )
        graph = {
            source: {
                "imports": set(),
                "importers": set(),
                "import_count": 0,
                "importer_count": 0,
            }
        }
        zone_map = FileZoneMap([source], [])

        entries, potential = detect_test_coverage(graph, zone_map, "rust")

        assert entries == []
        assert potential >= 3


class TestParseTestImports:
    def test_python_from_import(self, tmp_path):
        tf = _write_file(tmp_path, "test_x.py", "from mymod import func\n")
        prod = {str(tmp_path / "mymod.py")}
        prod_by_module = {"mymod": str(tmp_path / "mymod.py")}
        result = _parse_test_imports(tf, prod, prod_by_module)
        assert str(tmp_path / "mymod.py") in result

    def test_python_import_statement(self, tmp_path):
        tf = _write_file(tmp_path, "test_x.py", "import mymod\n")
        prod = {str(tmp_path / "mymod.py")}
        prod_by_module = {"mymod": str(tmp_path / "mymod.py")}
        result = _parse_test_imports(tf, prod, prod_by_module)
        assert str(tmp_path / "mymod.py") in result

    def test_python_relative_import_credits_package_siblings(self, tmp_path):
        """Relative imports reach the test package and its parent through wiring."""
        tf = _write_file(tmp_path, "pkg/tests/test_x.py", "from . import helper\n")
        sibling = _write_file(tmp_path, "pkg/tests/helper.py", "value = 1\n")
        prod = {sibling}
        prod_by_module = {}

        result = _parse_test_imports(tf, prod, prod_by_module, "python")

        assert result == {sibling}

    def test_python_level_two_relative_import_credits_parent_sibling(self, tmp_path):
        """Two-dot imports walk up from the test directory to the parent package."""
        tf = _write_file(tmp_path, "pkg/tests/test_x.py", "from .. import helper\n")
        parent = _write_file(tmp_path, "pkg/helper.py", "value = 1\n")
        prod = {parent}
        prod_by_module = {}

        result = _parse_test_imports(tf, prod, prod_by_module, "python")

        assert result == {parent}

    def test_python_one_dot_credits_package_helper(self, tmp_path):
        """One-dot imports from a package test credit the package's own helper."""
        tf = _write_file(tmp_path, "pkg/test_x.py", "from . import helper\n")
        helper = _write_file(tmp_path, "pkg/helper.py", "value = 1\n")
        prod = {helper}
        prod_by_module = {}

        result = _parse_test_imports(tf, prod, prod_by_module, "python")

        assert result == {helper}

    def test_ts_import(self, tmp_path):
        tf = _write_file(tmp_path, "test_x.ts", 'import { foo } from "./utils"\n')
        prod = {str(tmp_path / "utils.ts")}
        prod_by_module = {"utils": str(tmp_path / "utils.ts")}
        result = _parse_test_imports(tf, prod, prod_by_module)
        assert str(tmp_path / "utils.ts") in result

    def test_nonexistent_file(self):
        result = _parse_test_imports("/no/such/file.py", set(), {})
        assert result == set()

    def test_dotted_python_import(self, tmp_path):
        tf = _write_file(tmp_path, "test_x.py", "from pkg.sub.mod import func\n")
        prod_path = "pkg/sub/mod.py"
        prod = {prod_path}
        prod_by_module = {
            "pkg.sub.mod": prod_path,
            "pkg.sub": "pkg/sub/__init__.py",
            "mod": prod_path,
        }
        result = _parse_test_imports(tf, prod, prod_by_module)
        assert prod_path in result

    def test_python_resolution_index_built_once_per_scan(self, tmp_path, monkeypatch):
        """One read pass shares its production index across every test file."""
        import amussis.languages.python.test_coverage as py_tc

        builds: list[set[str]] = []
        real = py_tc.build_resolution_index

        def counting(production_files: set[str]):
            builds.append(production_files)
            return real(production_files)

        monkeypatch.setattr(py_tc, "build_resolution_index", counting)
        first = _write_file(tmp_path, "test_a.py", "import alpha\n")
        second = _write_file(tmp_path, "test_b.py", "import beta\n")
        alpha = _write_file(tmp_path, "alpha.py", "value = 1\n")
        beta = _write_file(tmp_path, "beta.py", "value = 2\n")
        production = {alpha, beta}
        prod_by_module = {"alpha": alpha, "beta": beta}

        with coverage_read_scope():
            assert _parse_test_imports(first, production, prod_by_module) == {alpha}
            assert _parse_test_imports(second, production, prod_by_module) == {beta}

        assert len(builds) == 1
        assert builds[0] is production


class TestGetTestFilesForProd:
    def test_typescript_dynamic_import_parsed_with_existing_graph_entry(self, tmp_path):
        prod_file = _write_file(tmp_path, "src/a.ts", "export const a = 1;\n")
        test_file = _write_file(
            tmp_path,
            "src/moduleCoverage.test.ts",
            (
                "it('imports module', async () => {\n"
                "  await import('./a');\n"
                "  await expect(import('./a')).resolves.toBeDefined();\n"
                "});\n"
            ),
        )
        graph = {test_file: {"imports": set()}}
        related = get_test_files_for_prod(prod_file, {test_file}, graph, "typescript")
        assert test_file in related


class TestTransitiveCoverage:
    def test_bfs_chain(self):
        """A→B→C: if A is directly tested, B and C are transitively tested."""
        graph = {
            "a.py": {"imports": {"b.py"}},
            "b.py": {"imports": {"c.py"}},
            "c.py": {"imports": set()},
        }
        production = {"a.py", "b.py", "c.py"}
        directly_tested = {"a.py"}
        result = transitive_coverage(directly_tested, graph, production)
        assert result == {"b.py", "c.py"}

    def test_stops_at_non_production(self):
        """BFS stops at files not in production set."""
        graph = {
            "a.py": {"imports": {"b.py", "vendor/lib.py"}},
            "b.py": {"imports": set()},
        }
        production = {"a.py", "b.py"}
        directly_tested = {"a.py"}
        result = transitive_coverage(directly_tested, graph, production)
        assert "vendor/lib.py" not in result
        assert result == {"b.py"}

    def test_excludes_directly_tested(self):
        """Directly tested files should NOT appear in transitive result."""
        graph = {
            "a.py": {"imports": {"b.py"}},
            "b.py": {"imports": set()},
        }
        production = {"a.py", "b.py"}
        directly_tested = {"a.py"}
        result = transitive_coverage(directly_tested, graph, production)
        assert "a.py" not in result
        assert result == {"b.py"}

    def test_empty_graph(self):
        result = transitive_coverage({"a.py"}, {}, {"a.py", "b.py"})
        assert result == set()

    def test_diamond_dependency(self):
        """A→B, A→C, B→D, C→D: D should only appear once."""
        graph = {
            "a.py": {"imports": {"b.py", "c.py"}},
            "b.py": {"imports": {"d.py"}},
            "c.py": {"imports": {"d.py"}},
            "d.py": {"imports": set()},
        }
        production = {"a.py", "b.py", "c.py", "d.py"}
        directly_tested = {"a.py"}
        result = transitive_coverage(directly_tested, graph, production)
        assert result == {"b.py", "c.py", "d.py"}

    def test_no_directly_tested(self):
        """Empty directly_tested → empty transitive."""
        graph = {"a.py": {"imports": {"b.py"}}}
        result = transitive_coverage(set(), graph, {"a.py", "b.py"})
        assert result == set()


class TestAnalyzeTestQuality:
    @pytest.mark.parametrize("module", ["np", "numpy"])
    def test_python_numpy_testing_assertions(self, tmp_path, module):
        content = (
            "def test_values():\n"
            f"    {module}.testing.assert_allclose(actual, expected)\n"
            f"    {module}.testing.assert_array_equal(actual, expected)\n"
            "\n"
            "def test_bounds():\n"
            f"    {module}.testing.assert_array_less(actual, upper_bound)\n"
        )
        tf = _write_file(tmp_path, "test_arrays.py", content)
        result = analyze_test_quality({tf}, "python")
        assert result[tf]["assertions"] == 3
        assert result[tf]["test_functions"] == 2
        assert result[tf]["quality"] not in {"assertion_free", "smoke"}

    def test_python_numpy_assertion_references_and_comments_do_not_count(self, tmp_path):
        content = (
            "def test_values():\n"
            "    helper = np.testing.assert_allclose\n"
            "    # np.testing.assert_array_equal(actual, expected)\n"
        )
        tf = _write_file(tmp_path, "test_references.py", content)
        result = analyze_test_quality({tf}, "python")
        assert result[tf]["assertions"] == 0


    def test_python_thorough(self, tmp_path):
        content = (
            "def test_a():\n"
            "    assert 1 == 1\n"
            "    assert 2 == 2\n"
            "    assert 3 == 3\n"
            "    assert 4 == 4\n"
        )
        tf = _write_file(tmp_path, "test_thorough.py", content)
        result = analyze_test_quality({tf}, "python")
        assert tf in result
        assert result[tf]["quality"] == "thorough"
        assert result[tf]["assertions"] >= 4
        assert result[tf]["test_functions"] == 1

    def test_python_adequate(self, tmp_path):
        content = "def test_a():\n    assert 1 == 1\n    assert 2 == 2\n"
        tf = _write_file(tmp_path, "test_adequate.py", content)
        result = analyze_test_quality({tf}, "python")
        assert result[tf]["quality"] in ("thorough", "adequate")

    def test_python_assertion_free(self, tmp_path):
        content = "def test_a():\n    pass\n"
        tf = _write_file(tmp_path, "test_noassert.py", content)
        result = analyze_test_quality({tf}, "python")
        assert result[tf]["quality"] == "assertion_free"
        assert result[tf]["assertions"] == 0
        assert result[tf]["test_functions"] == 1

    def test_python_over_mocked(self, tmp_path):
        content = (
            "def test_a(m1, m2, m3):\n"
            "    assert True\n"
            "\n"
            "# mocks scattered in setup\n"
            "@mock.patch('module.thing')\n"
            "@mock.patch('module.other')\n"
            "@mock.patch('module.third')\n"
        )
        tf = _write_file(tmp_path, "test_mocked.py", content)
        result = analyze_test_quality({tf}, "python")
        assert result[tf]["quality"] == "over_mocked"
        assert result[tf]["mocks"] > result[tf]["assertions"]

    def test_python_orchestration_seam_patches_not_over_mocked(self, tmp_path):
        lines = []
        for i in range(10):
            lines.append(f"def test_case_{i}(monkeypatch):")
            lines.append('    monkeypatch.setattr(ui, "show_header", lambda *a: None)')
            lines.append('    monkeypatch.setattr(ui, "print_footer", lambda *a: None)')
            lines.append('    monkeypatch.setattr(ui, "render_table", lambda *a: None)')
            lines.append('    monkeypatch.setattr(ui, "emit_hint", lambda *a: None)')
            lines.append(f"    assert run_case({i}) == {i}")
            lines.append(f"    assert collect({i}) == ['x{i}']")
            lines.append(f"    assert normalize({i}) == 'n{i}'")
            lines.append("")
        content = "\n".join(lines)
        tf = _write_file(tmp_path, "test_orchestration.py", content)
        result = analyze_test_quality({tf}, "python")
        assert result[tf]["mocks"] > result[tf]["assertions"]
        assert result[tf]["mocks"] == 40
        assert result[tf]["assertions"] == 30
        assert result[tf]["test_functions"] == 10
        assert result[tf]["quality"] != "over_mocked"

    def test_python_mock_fest_still_over_mocked(self, tmp_path):
        lines = []
        for i in range(3):
            lines.append(f"@patch('mod.thing{i}')")
            lines.append(f"def test_fest_{i}():")
            for j in range(8):
                lines.append(f"    m{i}_{j} = Mock()")
            lines.append(f"    assert m{i}_0.called")
            lines.append("")
        content = "\n".join(lines)
        tf = _write_file(tmp_path, "test_fest.py", content)
        result = analyze_test_quality({tf}, "python")
        assert result[tf]["mocks"] >= 20
        assert result[tf]["assertions"] <= 6
        assert result[tf]["quality"] == "over_mocked"

    def test_python_absolute_surplus_backstop_flags_vacuously_padded_patches(self, tmp_path):
        """Patching 20 seams under one test with three tautological asserts cannot pass the density band."""
        lines = [f"@mock.patch('mod.thing{i}')" for i in range(20)]
        lines += [
            "def test_padded():",
            "    assert True",
            "    assert True",
            "    assert True",
            "",
        ]
        tf = _write_file(tmp_path, "test_padded_patches.py", "\n".join(lines))
        result = analyze_test_quality({tf}, "python")
        assert result[tf]["mocks"] == 20
        assert result[tf]["assertions"] == 3
        assert result[tf]["test_functions"] == 1
        assert result[tf]["quality"] == "over_mocked"

    def test_python_absolute_surplus_backstop_flags_wide_vacuous_padding(self, tmp_path):
        """A hundred Mock() lines padded with vacuous asserts across two tests stay flagged by the per-test ceiling."""
        lines = []
        for f in range(2):
            lines.append(f"def test_fest_{f}():")
            lines.extend(f"    m{f} = Mock()" for _ in range(50))
            lines += [
                f"    assert m{f}.called",
                f"    assert m{f}.called",
                f"    assert m{f}.called",
                "",
            ]
        tf = _write_file(tmp_path, "test_wide_fest.py", "\n".join(lines))
        result = analyze_test_quality({tf}, "python")
        assert result[tf]["mocks"] == 100
        assert result[tf]["assertions"] == 6
        assert result[tf]["test_functions"] == 2
        assert result[tf]["quality"] == "over_mocked"

    def test_python_thorough_with_mock_seams_stays_thorough(self, tmp_path):
        """A small genuinely thorough file with two mock seams keeps the thorough grade."""
        content = (
            "@mock.patch('mod.thing')\n"
            "def test_d1():\n"
            "    assert True\n"
            "    assert True\n"
            "    assert True\n"
            "\n"
            "def test_d2():\n"
            "    assert True\n"
            "    assert True\n"
            "    assert True\n"
            "\n"
            "@mock.patch('mod.other')\n"
            "def test_d3():\n"
            "    assert True\n"
            "    assert True\n"
            "    assert True\n"
        )
        tf = _write_file(tmp_path, "test_seamed_thorough.py", content)
        result = analyze_test_quality({tf}, "python")
        assert result[tf]["mocks"] == 2
        assert result[tf]["assertions"] == 9
        assert result[tf]["test_functions"] == 3
        assert result[tf]["quality"] == "thorough"

    def test_python_counts_multiple_test_functions(self, tmp_path):
        content = (
            "def test_a():\n"
            "    assert True\n"
            "\n"
            "def test_b():\n"
            "    pass\n"
            "\n"
            "def test_c():\n"
            "    pass\n"
        )
        tf = _write_file(tmp_path, "test_multi.py", content)
        result = analyze_test_quality({tf}, "python")
        assert result[tf]["test_functions"] == 3
        assert result[tf]["quality"] == "smoke"

    def test_typescript_snapshot_heavy(self, tmp_path):
        content = (
            'it("renders", () => {\n'
            "  expect(component).toMatchSnapshot();\n"
            "  expect(component).toMatchSnapshot();\n"
            "  expect(component).toMatchSnapshot();\n"
            "});\n"
        )
        tf = _write_file(tmp_path, "utils.test.ts", content)
        result = analyze_test_quality({tf}, "typescript")
        assert result[tf]["quality"] == "snapshot_heavy"
        assert result[tf]["snapshots"] >= 3

    def test_python_smoke(self, tmp_path):
        """TS test function count supports smoke classification (<1 assertion per test)."""
        content = (
            'it("a", () => {});\n'
            'it("b", () => {});\n'
            'it("c", () => {});\n'
            "expect(foo).toBe(1);\n"
        )
        tf = _write_file(tmp_path, "smoke.test.ts", content)
        result = analyze_test_quality({tf}, "typescript")
        assert result[tf]["quality"] == "smoke"

    def test_typescript_placeholder_smoke(self, tmp_path):
        content = (
            "import './someModule';\n"
            "import { describe, it, expect } from 'vitest';\n\n"
            "describe('coverage smoke: path/to/file.ts', () => {\n"
            "  it('has direct test coverage entry', () => {\n"
            "    expect(true).toBe(true);\n"
            "  });\n"
            "});\n"
        )
        tf = _write_file(tmp_path, "placeholder.test.ts", content)
        result = analyze_test_quality({tf}, "typescript")
        assert result[tf]["quality"] == "placeholder_smoke"
        assert result[tf]["placeholder"] is True

    def test_typescript_tobedefined_dynamic_import_smoke(self, tmp_path):
        content = (
            "const moduleLoaders = [\n"
            "  () => import('./a'),\n"
            "  () => import('./b'),\n"
            "  () => import('./c'),\n"
            "];\n"
            "it('imports all modules', async () => {\n"
            "  for (const loadModule of moduleLoaders) {\n"
            "    await expect(loadModule()).resolves.toBeDefined();\n"
            "  }\n"
            "});\n"
        )
        tf = _write_file(tmp_path, "moduleCoverage.test.ts", content)
        result = analyze_test_quality({tf}, "typescript")
        assert result[tf]["quality"] == "placeholder_smoke"
        assert result[tf]["placeholder"] is True

    def test_no_test_functions(self, tmp_path):
        content = "# just a comment\nprint('hello')\n"
        tf = _write_file(tmp_path, "test_empty.py", content)
        result = analyze_test_quality({tf}, "python")
        assert result[tf]["quality"] == "no_tests"

    def test_nonexistent_file_skipped(self):
        result = analyze_test_quality({"/no/such/file.py"}, "python")
        assert "/no/such/file.py" not in result

    def test_typescript_adequate(self, tmp_path):
        content = (
            'test("does thing", () => {\n'
            "  expect(foo).toBe(1);\n"
            "  expect(bar).toBe(2);\n"
            "});\n"
        )
        tf = _write_file(tmp_path, "foo.test.ts", content)
        result = analyze_test_quality({tf}, "typescript")
        assert result[tf]["quality"] in ("thorough", "adequate")


class TestDetectTestCoverage:
    def test_zero_production_files(self, tmp_path):
        """No production files → empty results, potential=0."""
        test_f = _write_file(
            tmp_path, "test_foo.py", "def test_x():\n    assert True\n"
        )
        zone_map = _make_zone_map([test_f])
        graph = {}
        entries, potential = detect_test_coverage(graph, zone_map, "python")
        assert entries == []
        assert potential == 0

    def test_zero_test_files_with_production(self, tmp_path):
        """Production files but no tests → untested_module issues."""
        prod_f = _write_file(
            tmp_path, "app.py", "def main():\n    pass\n" + "# code\n" * 13
        )
        zone_map = _make_zone_map([prod_f])
        graph = {prod_f: {"imports": set(), "importer_count": 0}}
        entries, potential = detect_test_coverage(graph, zone_map, "python")
        assert potential > 0
        assert len(entries) >= 1
        assert entries[0]["detail"]["kind"] == "untested_module"
        assert "loc_weight" in entries[0]["detail"]

    def test_typescript_dynamic_import_smoke_produces_placeholder_issues(
        self, tmp_path
    ):
        prod_a = _write_file(tmp_path, "src/a.ts", ("export function a(v: number) {\n  return v + 1;\n}\n" * 4))
        prod_b = _write_file(tmp_path, "src/b.ts", ("export function b(v: number) {\n  return v + 2;\n}\n" * 4))
        prod_c = _write_file(tmp_path, "src/c.ts", ("export function c(v: number) {\n  return v + 3;\n}\n" * 4))
        test_f = _write_file(
            tmp_path,
            "src/moduleCoverage.test.ts",
            (
                "const moduleLoaders = [\n"
                "  () => import('./a'),\n"
                "  () => import('./b'),\n"
                "  () => import('./c'),\n"
                "];\n"
                "it('imports all modules', async () => {\n"
                "  for (const loadModule of moduleLoaders) {\n"
                "    await expect(loadModule()).resolves.toBeDefined();\n"
                "  }\n"
                "});\n"
            ),
        )
        all_files = [prod_a, prod_b, prod_c, test_f]
        zone_map = _make_zone_map(all_files)
        graph = {
            prod_a: {"imports": set(), "importer_count": 0},
            prod_b: {"imports": set(), "importer_count": 0},
            prod_c: {"imports": set(), "importer_count": 0},
            test_f: {"imports": set()},
        }

        entries, potential = detect_test_coverage(graph, zone_map, "typescript")
        assert potential > 0
        placeholders = [
            entry
            for entry in entries
            if entry.get("detail", {}).get("kind") == "placeholder_test"
        ]
        assert placeholders
        assert any(
            entry.get("detail", {}).get("test_file") == test_f for entry in placeholders
        )

    def test_production_with_direct_test(self, tmp_path):
        """Production file with a direct test → no untested issue."""
        prod_f = _write_file(tmp_path, "utils.py", "def foo():\n    return 1\n" * 10)
        test_f = _write_file(
            tmp_path,
            "test_utils.py",
            "def test_foo():\n    assert True\n    assert True\n    assert True\n",
        )
        all_files = [prod_f, test_f]
        zone_map = _make_zone_map(all_files)
        graph = {
            prod_f: {"imports": set(), "importer_count": 0},
            test_f: {"imports": {prod_f}},
        }
        entries, potential = detect_test_coverage(graph, zone_map, "python")
        assert potential > 0
        untested = [
            e
            for e in entries
            if e["detail"]["kind"] in ("untested_module", "untested_critical")
        ]
        assert untested == []

    def test_transitive_only_issue(self, tmp_path):
        """Production file covered only transitively → transitive_only issue."""
        prod_a = _write_file(
            tmp_path, "a.py", "import b\ndef run():\n    pass\n" + "# code\n" * 13
        )
        prod_b = _write_file(
            tmp_path, "b.py", "def helper():\n    pass\n" + "# code\n" * 13
        )
        test_a = _write_file(
            tmp_path,
            "test_a.py",
            "def test_a():\n    assert True\n    assert True\n    assert True\n",
        )
        all_files = [prod_a, prod_b, test_a]
        zone_map = _make_zone_map(all_files)
        graph = {
            prod_a: {"imports": {prod_b}, "importer_count": 0},
            prod_b: {"imports": set(), "importer_count": 1},
            test_a: {"imports": {prod_a}},
        }
        entries, potential = detect_test_coverage(graph, zone_map, "python")
        assert potential > 0
        trans_entries = [e for e in entries if e["detail"]["kind"] == "transitive_only"]
        assert len(trans_entries) == 1
        assert trans_entries[0]["file"] == prod_b
        assert "loc_weight" in trans_entries[0]["detail"]

    def test_python_owner_boundary_credits_split_children(self, tmp_path):
        """Tests driving a facade owner cover its split ``owner_*`` siblings.

        Regression for the false-positive class where
        ``languages/csharp/detectors/deps_support_*.py`` and
        ``languages/typescript/detectors/deps/runtime.py`` were flagged
        ``transitive_only`` although the repo's tests drive them behaviorally
        through the deps facade they were split out of.
        """
        owner = _write_file(
            tmp_path,
            "deps.py",
            "from deps_support_razor import build_view_index\n"
            "from deps_support_projects import find_csproj_files\n"
            "def run():\n    pass\n" + "# owner\n" * 13,
        )
        child_a = _write_file(
            tmp_path,
            "deps_support_razor.py",
            "def build_view_index():\n    pass\n" + "# child a\n" * 13,
        )
        child_b = _write_file(
            tmp_path,
            "deps_support_projects.py",
            "def find_csproj_files():\n    pass\n" + "# child b\n" * 13,
        )
        unrelated = _write_file(
            tmp_path,
            "unrelated.py",
            "def unrelated():\n    pass\n" + "# unrelated\n" * 13,
        )
        test_owner = _write_file(
            tmp_path,
            "test_deps.py",
            "import deps\n"
            "def test_deps():\n    assert True\n    assert True\n    assert True\n",
        )
        all_files = [owner, child_a, child_b, unrelated, test_owner]
        zone_map = _make_zone_map(all_files)
        graph = {
            owner: {"imports": {child_a, child_b}, "importer_count": 0},
            child_a: {"imports": set(), "importer_count": 1},
            child_b: {"imports": set(), "importer_count": 1},
            unrelated: {"imports": set(), "importer_count": 1},
            test_owner: {"imports": {owner}},
        }

        entries, potential = detect_test_coverage(graph, zone_map, "python")

        assert potential > 0
        for child in (child_a, child_b):
            assert not any(entry["file"] == child for entry in entries)
        assert any(entry["file"] == unrelated for entry in entries)

    def test_python_package_owner_credits_subpackage_children(self, tmp_path):
        """Tests importing a package ``__init__`` cover its subpackage modules.

        Regression for ``languages/typescript/detectors/deps/runtime.py``
        flagged ``transitive_only`` although ``test_ts_deps.py`` drives it
        through the ``deps`` package ``__init__``.
        """
        owner = _write_file(
            tmp_path,
            "deps/__init__.py",
            "from deps.runtime import build_dynamic_import_targets\n"
            "def run():\n    pass\n" + "# owner\n" * 13,
        )
        child = _write_file(
            tmp_path,
            "deps/runtime.py",
            "def build_dynamic_import_targets():\n    pass\n" + "# child\n" * 13,
        )
        test_owner = _write_file(
            tmp_path,
            "test_deps.py",
            "import deps\n"
            "def test_deps():\n    assert True\n    assert True\n    assert True\n",
        )
        all_files = [owner, child, test_owner]
        zone_map = _make_zone_map(all_files)
        graph = {
            owner: {"imports": {child}, "importer_count": 0},
            child: {"imports": set(), "importer_count": 1},
            test_owner: {"imports": {owner}},
        }

        entries, potential = detect_test_coverage(graph, zone_map, "python")

        assert potential > 0
        assert not any(entry["file"] == child for entry in entries)

    def test_python_unrelated_importer_child_stays_transitive_gap(self, tmp_path):
        """A transitively imported helper that is not an owner child still flags.

        Guards against the promotion rule becoming a blanket suppression of
        every ``transitive_only`` finding: ``helper.py`` shares no owner
        relationship with the tested ``a.py`` (no package membership, no
        ``a_*`` split prefix), so the gap must survive.
        """
        owner = _write_file(
            tmp_path, "a.py", "import helper\ndef run():\n    pass\n" + "# code\n" * 13
        )
        helper = _write_file(
            tmp_path, "helper.py", "def helper():\n    pass\n" + "# code\n" * 13
        )
        test_owner = _write_file(
            tmp_path,
            "test_a.py",
            "def test_a():\n    assert True\n    assert True\n    assert True\n",
        )
        all_files = [owner, helper, test_owner]
        zone_map = _make_zone_map(all_files)
        graph = {
            owner: {"imports": {helper}, "importer_count": 0},
            helper: {"imports": set(), "importer_count": 1},
            test_owner: {"imports": {owner}},
        }

        entries, potential = detect_test_coverage(graph, zone_map, "python")

        assert potential > 0
        trans_entries = [e for e in entries if e["detail"]["kind"] == "transitive_only"]
        assert len(trans_entries) == 1
        assert trans_entries[0]["file"] == helper

    def test_rust_owner_boundary_credits_child_modules(self, tmp_path):
        """Rust domain tests cover implementation children behind that owner."""
        owner = _write_file(
            tmp_path,
            "src/domain.rs",
            "pub fn run() {}\n" + "// owner\n" * 13,
        )
        child = _write_file(
            tmp_path,
            "src/domain/loading.rs",
            "pub fn load() {}\n" + "// child\n" * 13,
        )
        test_owner = _write_file(
            tmp_path,
            "tests/domain.rs",
            "#[test]\nfn domain() { assert!(true); assert!(true); assert!(true); }\n",
        )
        all_files = [owner, child, test_owner]
        zone_map = _make_zone_map(all_files)
        graph = {
            owner: {"imports": {child}, "importer_count": 1},
            child: {"imports": set(), "importer_count": 1},
            test_owner: {"imports": {owner}},
        }

        entries, potential = detect_test_coverage(graph, zone_map, "rust")

        assert potential > 0
        assert not any(entry["file"] == child for entry in entries)

    def test_untested_critical_high_importers(self, tmp_path):
        """Untested file with >=10 importers → untested_critical (tier 2).

        Must have at least one test file to enter _generate_issues path
        (otherwise _no_tests_issues is used, which always emits untested_module).
        """
        prod_f = _write_file(
            tmp_path, "core.py", "def process():\n    pass\n" + "# critical code\n" * 13
        )
        other_prod = _write_file(
            tmp_path, "other.py", "def run():\n    pass\n" + "# other\n" * 13
        )
        test_other = _write_file(
            tmp_path,
            "test_other.py",
            "def test_other():\n    assert True\n    assert True\n    assert True\n",
        )
        all_files = [prod_f, other_prod, test_other]
        zone_map = _make_zone_map(all_files)
        graph = {
            prod_f: {"imports": set(), "importer_count": 15},
            other_prod: {"imports": set(), "importer_count": 0},
            test_other: {"imports": {other_prod}},
        }
        entries, potential = detect_test_coverage(graph, zone_map, "python")
        assert potential > 0
        critical = [e for e in entries if e["detail"]["kind"] == "untested_critical"]
        assert len(critical) == 1
        assert critical[0]["file"] == prod_f
        assert critical[0]["tier"] == 2
        assert "loc_weight" in critical[0]["detail"]

    def test_untested_module_low_importers(self, tmp_path):
        """Untested file with low importer count → untested_module (tier 3)."""
        prod_f = _write_file(
            tmp_path, "helper.py", "def helper():\n    pass\n" + "# helper code\n" * 13
        )
        zone_map = _make_zone_map([prod_f])
        graph = {prod_f: {"imports": set(), "importer_count": 2}}
        entries, potential = detect_test_coverage(graph, zone_map, "python")
        assert potential > 0
        assert len(entries) >= 1
        assert entries[0]["detail"]["kind"] == "untested_module"
        assert entries[0]["tier"] == 3

    def test_extra_test_files(self, tmp_path):
        """extra_test_files parameter adds external test files to coverage."""
        prod_f = _write_file(
            tmp_path, "src/utils.py", "def foo():\n    return 1\n" * 10
        )
        ext_test = _write_file(
            tmp_path,
            "external/test_utils.py",
            "def test_foo():\n    assert True\n    assert True\n    assert True\n",
        )
        zone_map = _make_zone_map([prod_f])
        graph = {
            prod_f: {"imports": set(), "importer_count": 0},
            ext_test: {"imports": {prod_f}},
        }
        entries, potential = detect_test_coverage(
            graph,
            zone_map,
            "python",
            extra_test_files={ext_test},
        )
        assert potential > 0
        untested = [
            e
            for e in entries
            if e["detail"]["kind"] in ("untested_module", "untested_critical")
        ]
        assert untested == []

    def test_loc_weighted_potential(self, tmp_path):
        """Potential is LOC-weighted: sum of sqrt(loc) capped at 50."""
        prod_big = _write_file(
            tmp_path, "big.py", "def run():\n    pass\n" + "x = 1\n" * 98
        )
        prod_small = _write_file(
            tmp_path, "small.py", "def run():\n    pass\n" + "x = 1\n" * 23
        )
        zone_map = _make_zone_map([prod_big, prod_small])
        graph = {
            prod_big: {"imports": set(), "importer_count": 0},
            prod_small: {"imports": set(), "importer_count": 0},
        }
        entries, potential = detect_test_coverage(graph, zone_map, "python")
        expected = round(math.sqrt(100) + math.sqrt(25))
        assert potential == expected

    def test_small_files_excluded(self, tmp_path):
        """Files below _MIN_LOC threshold are not scorable."""
        tiny = _write_file(tmp_path, "tiny.py", "x = 1\n")
        zone_map = _make_zone_map([tiny])
        graph = {tiny: {"imports": set(), "importer_count": 0}}
        entries, potential = detect_test_coverage(graph, zone_map, "python")
        assert potential == 0
        assert entries == []

    def test_quality_issue_assertion_free(self, tmp_path):
        """Directly tested file with assertion-free test → quality issue."""
        prod_f = _write_file(tmp_path, "utils.py", "def foo():\n    return 1\n" * 10)
        test_f = _write_file(
            tmp_path,
            "test_utils.py",
            "def test_foo():\n    pass\n",
        )
        all_files = [prod_f, test_f]
        zone_map = _make_zone_map(all_files)
        graph = {
            prod_f: {"imports": set(), "importer_count": 0},
            test_f: {"imports": {prod_f}},
        }
        entries, potential = detect_test_coverage(graph, zone_map, "python")
        assert potential > 0
        qual_entries = [
            e for e in entries if e["detail"]["kind"] == "assertion_free_test"
        ]
        assert len(qual_entries) == 1
        assert qual_entries[0]["file"] == prod_f

    def test_quality_issue_placeholder_test(self, tmp_path):
        """Placeholder coverage smoke tests should be flagged explicitly."""
        prod_f = _write_file(tmp_path, "utils.ts", "export const foo = 1;\n" * 12)
        test_f = _write_file(
            tmp_path,
            "utils.test.ts",
            (
                "import './utils';\n"
                "import { describe, it, expect } from 'vitest';\n\n"
                "describe('coverage smoke: src/utils.ts', () => {\n"
                "  it('has direct test coverage entry', () => {\n"
                "    expect(true).toBe(true);\n"
                "  });\n"
                "});\n"
            ),
        )
        zone_map = _make_zone_map([prod_f, test_f])
        graph = {
            prod_f: {"imports": set(), "importer_count": 0},
            test_f: {"imports": {prod_f}},
        }
        entries, _potential = detect_test_coverage(graph, zone_map, "typescript")
        placeholder_entries = [
            e for e in entries if e["detail"]["kind"] == "placeholder_test"
        ]
        assert len(placeholder_entries) == 1
        assert placeholder_entries[0]["file"] == prod_f

    def test_placeholder_smoke_not_reported_when_adequate_direct_test_exists(
        self, tmp_path
    ):
        """A good direct test should suppress placeholder-smoke quality noise."""
        prod_f = _write_file(tmp_path, "utils.ts", "export const foo = 1;\n" * 12)
        placeholder_test = _write_file(
            tmp_path,
            "utils.placeholder.test.ts",
            (
                "import './utils';\n"
                "import { describe, it, expect } from 'vitest';\n\n"
                "describe('coverage smoke: src/utils.ts', () => {\n"
                "  it('has direct test coverage entry', () => {\n"
                "    expect(true).toBe(true);\n"
                "  });\n"
                "});\n"
            ),
        )
        adequate_test = _write_file(
            tmp_path,
            "utils.behavior.test.ts",
            (
                "import { describe, it, expect } from 'vitest';\n"
                "import { foo } from './utils';\n\n"
                "describe('utils', () => {\n"
                "  it('keeps value stable', () => {\n"
                "    expect(foo).toBe(1);\n"
                "    expect(typeof foo).toBe('number');\n"
                "    expect(foo > 0).toBe(true);\n"
                "  });\n"
                "});\n"
            ),
        )
        zone_map = _make_zone_map([prod_f, placeholder_test, adequate_test])
        graph = {
            prod_f: {"imports": set(), "importer_count": 0},
            placeholder_test: {"imports": {prod_f}},
            adequate_test: {"imports": {prod_f}},
        }

        entries, _potential = detect_test_coverage(graph, zone_map, "typescript")
        quality_entries = [e for e in entries if e.get("file") == prod_f and e.get("detail", {}).get("kind") in {
            "assertion_free_test",
            "placeholder_test",
            "shallow_tests",
            "over_mocked",
            "snapshot_heavy",
        }]
        assert quality_entries == []

    def test_multiple_weak_direct_tests_emit_single_highest_priority_issue(
        self, tmp_path
    ):
        """Direct-test quality should produce one representative issue per module."""
        prod_f = _write_file(tmp_path, "utils.ts", "export const foo = 1;\n" * 12)
        placeholder_test = _write_file(
            tmp_path,
            "utils.placeholder.test.ts",
            (
                "import './utils';\n"
                "import { describe, it, expect } from 'vitest';\n\n"
                "describe('coverage smoke: src/utils.ts', () => {\n"
                "  it('has direct test coverage entry', () => {\n"
                "    expect(true).toBe(true);\n"
                "  });\n"
                "});\n"
            ),
        )
        smoke_test = _write_file(
            tmp_path,
            "utils.smoke.test.ts",
            (
                "import { describe, it, expect } from 'vitest';\n"
                "import { foo } from './utils';\n\n"
                "describe('utils smoke', () => {\n"
                "  it('a', () => {});\n"
                "  it('b', () => {});\n"
                "  it('c', () => { expect(foo).toBe(1); });\n"
                "});\n"
            ),
        )
        zone_map = _make_zone_map([prod_f, placeholder_test, smoke_test])
        graph = {
            prod_f: {"imports": set(), "importer_count": 0},
            placeholder_test: {"imports": {prod_f}},
            smoke_test: {"imports": {prod_f}},
        }

        entries, _potential = detect_test_coverage(graph, zone_map, "typescript")
        quality_entries = [
            e for e in entries if e.get("file") == prod_f and e.get("detail", {}).get("kind") in {
                "assertion_free_test",
                "placeholder_test",
                "shallow_tests",
                "over_mocked",
                "snapshot_heavy",
            }
        ]
        assert len(quality_entries) == 1
        assert quality_entries[0]["detail"]["kind"] == "placeholder_test"

    def test_naming_convention_mapping(self, tmp_path):
        """Test file matched by naming convention (no graph import edge)."""
        prod_f = _write_file(tmp_path, "utils.py", "def foo():\n    return 1\n" * 10)
        test_f = _write_file(
            tmp_path,
            "test_utils.py",
            "def test_foo():\n    assert True\n    assert True\n    assert True\n",
        )
        all_files = [prod_f, test_f]
        zone_map = _make_zone_map(all_files)
        graph = {
            prod_f: {"imports": set(), "importer_count": 0},
            test_f: {"imports": set()},
        }
        entries, potential = detect_test_coverage(graph, zone_map, "python")
        assert potential > 0
        untested = [
            e
            for e in entries
            if e["detail"]["kind"] in ("untested_module", "untested_critical")
        ]
        assert untested == []

class TestDynamicImportCrediting:
    """Literal-target dynamic imports credit the loaded module.

    Modules loaded via ``importlib.import_module`` / by-path script loads are
    invisible to static import parsing. When the dynamic target is a literal
    (or a same-file string constant / parametrize row feeding the call), the
    coverage mapper credits it; computed names stay blind by design. The test
    file name deliberately matches no production file so only the dynamic-load
    crediting can clear the gap.
    """

    PROD_BODY = "def foo():\n    return 1\n" * 10
    TEST_NAME = "test_dynamic_loader.py"

    def _coverage_entries(self, tmp_path, test_source: str, prod_name: str):
        prod_f = _write_file(tmp_path, prod_name, self.PROD_BODY)
        test_f = _write_file(tmp_path, self.TEST_NAME, test_source)
        zone_map = _make_zone_map([prod_f, test_f])
        graph = {
            prod_f: {"imports": set(), "importer_count": 1},
            test_f: {"imports": set()},
        }
        entries, potential = detect_test_coverage(graph, zone_map, "python")
        gap_kinds = ("untested_module", "untested_critical", "transitive_only")
        gaps = [e for e in entries if e["detail"].get("kind") in gap_kinds]
        return prod_f, gaps

    def test_literal_import_module_credits_target(self, tmp_path):
        prod_f, gaps = self._coverage_entries(
            tmp_path,
            "import importlib\n"
            "\n"
            "def test_loads():\n"
            "    mod = importlib.import_module('score_update')\n"
            "    assert mod is not None\n",
            "score_update.py",
        )
        assert [g["file"] for g in gaps] == []

    def test_from_import_alias_literal_credits_target(self, tmp_path):
        _prod_f, gaps = self._coverage_entries(
            tmp_path,
            "from importlib import import_module\n"
            "\n"
            "def test_loads():\n"
            "    mod = import_module('score_update')\n"
            "    assert mod is not None\n",
            "score_update.py",
        )
        assert [g["file"] for g in gaps] == []

    def test_variable_path_script_load_credits_target(self, tmp_path):
        """Multi-statement Path chains load a script by path; credit it."""
        _prod_f, gaps = self._coverage_entries(
            tmp_path,
            "import importlib.util\n"
            "from pathlib import Path\n"
            "\n"
            "ROOT = Path(__file__).resolve().parents[2]\n"
            "SCRIPTS = ROOT / 'scripts'\n"
            "SCRIPT = SCRIPTS / 'scan_blobs.py'\n"
            "\n"
            "def test_loads():\n"
            "    spec = importlib.util.spec_from_file_location('mod', SCRIPT)\n"
            "    assert spec is not None\n",
            "scripts/scan_blobs.py",
        )
        assert [g["file"] for g in gaps] == []

    def test_path_load_gate_does_not_need_import_module_substring(self, tmp_path):
        """A file using only spec_from_file_location is still credited.

        The cheap substring gate must cover by-path loaders too, or files
        that never mention import_module are silently skipped.
        """
        from amussis.languages.python.test_coverage import (
            extract_dynamic_import_specs,
        )

        content = (
            "import importlib.util\n"
            "from pathlib import Path\n"
            "SCRIPT = Path('scripts') / 'scan_blobs.py'\n"
            "spec = importlib.util.spec_from_file_location('m', SCRIPT)\n"
        )
        assert "import_module" not in content
        assert extract_dynamic_import_specs(content) == [
            "scripts/scan_blobs.py",
            "scan_blobs.py",
        ]

    def test_parametrize_literal_rows_credit_target(self, tmp_path):
        _prod_f, gaps = self._coverage_entries(
            tmp_path,
            "import importlib\n"
            "import pytest\n"
            "\n"
            "@pytest.mark.parametrize(\n"
            "    'module_path,attr_name',\n"
            "    [\n"
            "        ('score_update', 'apply_score'),\n"
            "        ('score_update', 'reset_score'),\n"
            "    ],\n"
            ")\n"
            "def test_entry_points(module_path, attr_name):\n"
            "    module = importlib.import_module(module_path)\n"
            "    assert hasattr(module, attr_name)\n",
            "score_update.py",
        )
        assert [g["file"] for g in gaps] == []

    def test_parametrize_grouped_rows_credit_target(self, tmp_path):
        """Rows reached only through ``+`` concatenation of tables stay credited.

        The credited module lives in the RIGHT operand, so removing concat
        support from table resolution turns this test red: the left operand
        alone cannot explain a pass.
        """
        _prod_f, gaps = self._coverage_entries(
            tmp_path,
            "import importlib\n"
            "import pytest\n"
            "\n"
            "EXTRA = [('score_update', 'apply_score')]\n"
            "ROWS = [('unused_other_module', 'x')] + EXTRA\n"
            "\n"
            "@pytest.mark.parametrize('module_path,attr_name', ROWS)\n"
            "def test_entry_points(module_path, attr_name):\n"
            "    module = importlib.import_module(module_path)\n"
            "    assert hasattr(module, attr_name)\n",
            "score_update.py",
        )
        assert [g["file"] for g in gaps] == []

    def test_name_bound_to_one_literal_credits_target(self, tmp_path):
        """A name bound consistently to one literal feeds the load; credit it."""
        _prod_f, gaps = self._coverage_entries(
            tmp_path,
            "import importlib\n"
            "\n"
            "MODULE = 'score_update'\n"
            "\n"
            "def test_loads():\n"
            "    mod = importlib.import_module(MODULE)\n"
            "    assert mod is not None\n",
            "score_update.py",
        )
        assert [g["file"] for g in gaps] == []

    def test_computed_binding_with_unrelated_literal_stays_blind(self, tmp_path):
        """A computed load arg is not credited via an unrelated same-name literal.

        ``name`` is bound to a computed value at the call site and to a plain
        literal only inside an unrelated helper; crediting that literal would
        mint a false credit for a genuinely dynamic load.
        """
        prod_f, gaps = self._coverage_entries(
            tmp_path,
            "import importlib\n"
            "\n"
            "def _compute(name):\n"
            "    return f'score_{name}'\n"
            "\n"
            "def test_loads():\n"
            "    name = _compute('update')\n"
            "    mod = importlib.import_module(name)\n"
            "    assert mod is not None\n"
            "\n"
            "def _helper():\n"
            "    name = 'score_update'\n"
            "\n"
            "def test_other():\n"
            "    assert _helper() is None\n",
            "score_update.py",
        )
        assert [(g["file"], g["detail"]["kind"]) for g in gaps] == [
            (prod_f, "untested_module")
        ]


    def test_parametrize_table_via_name_and_concat_credits_target(self, tmp_path):
        """Rows bound to a module-level table (incl. ``+`` concatenations) credit.

        Direct-coverage test suites declare their tables once and reuse them
        across parametrize decorators; the table must be followed through the
        same-file binding for crediting to fire.
        """
        _prod_f, gaps = self._coverage_entries(
            tmp_path,
            "import importlib\n"
            "import pytest\n"
            "\n"
            "FIRST = ('score_update', 'apply_score')\n"
            "SECOND = ('score_update', 'reset_score')\n"
            "TABLE = (FIRST, SECOND)\n"
            "\n"
            "@pytest.mark.parametrize('module_path,attr_name', TABLE)\n"
            "def test_entry_points(module_path, attr_name):\n"
            "    module = importlib.import_module(module_path)\n"
            "    assert hasattr(module, attr_name)\n",
            "score_update.py",
        )
        assert [g["file"] for g in gaps] == []

    def test_computed_name_stays_blind(self, tmp_path):
        """f-string / computed dynamic names are NOT credited (documented scope)."""
        prod_f, gaps = self._coverage_entries(
            tmp_path,
            "import importlib\n"
            "\n"
            "def test_loads(name):\n"
            "    mod = importlib.import_module(f'score_{name}')\n"
            "    assert mod is not None\n",
            "score_update.py",
        )
        assert [(g["file"], g["detail"]["kind"]) for g in gaps] == [
            (prod_f, "untested_module")
        ]

    def test_unrelated_parametrize_string_not_credited(self, tmp_path):
        """Parametrize strings that never feed a dynamic-load call stay blind."""
        prod_f = _write_file(tmp_path, "score_update.py", self.PROD_BODY)
        decoy_f = _write_file(tmp_path, "decoy_module.py", self.PROD_BODY)
        test_f = _write_file(
            tmp_path,
            "test_mixed.py",
            "import importlib\n"
            "import pytest\n"
            "\n"
            "@pytest.mark.parametrize('msg', ['decoy_module.looks_like_a_module'])\n"
            "def test_message(msg):\n"
            "    assert msg\n"
            "\n"
            "def test_loads():\n"
            "    mod = importlib.import_module('score_update')\n"
            "    assert mod is not None\n",
        )
        zone_map = _make_zone_map([prod_f, decoy_f, test_f])
        graph = {
            prod_f: {"imports": set(), "importer_count": 1},
            decoy_f: {"imports": set(), "importer_count": 0},
            test_f: {"imports": set()},
        }
        entries, potential = detect_test_coverage(graph, zone_map, "python")
        gap_kinds = ("untested_module", "untested_critical", "transitive_only")
        gaps = [e for e in entries if e["detail"].get("kind") in gap_kinds]
        # score_update is credited via its literal dynamic load; the decoy
        # string never feeds import_module and must not credit decoy_module.
        assert [(g["file"], g["detail"]["kind"]) for g in gaps] == [
            (decoy_f, "untested_module")
        ]
