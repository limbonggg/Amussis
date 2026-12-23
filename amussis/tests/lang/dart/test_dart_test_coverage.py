"""Tests for Dart test-coverage language hooks."""

from __future__ import annotations

from unittest.mock import patch

import pytest

import amussis.languages.dart.test_coverage as dart_cov
from amussis.base.runtime_state import RuntimeContext, runtime_scope


def test_strip_test_markers_for_dart():
    assert dart_cov.strip_test_markers("service_test.dart") == "service.dart"
    assert dart_cov.strip_test_markers("service.dart") is None


def test_parse_test_import_specs_extracts_imports():
    content = (
        "import 'package:app/service.dart';\n"
        "import '../helpers/mock.dart';\n"
    )
    specs = dart_cov.parse_test_import_specs(content, "")
    assert specs == ["package:app/service.dart", "../helpers/mock.dart"]


def test_map_test_to_source_prefers_lib_path(tmp_path):
    (tmp_path / "pubspec.yaml").write_text("name: app\n")
    source = tmp_path / "lib" / "service.dart"
    source.parent.mkdir(parents=True)
    source.write_text("class Service {}")

    test_path = tmp_path / "test" / "service_test.dart"
    test_path.parent.mkdir(parents=True)
    test_path.write_text("import 'package:test/test.dart';")

    production = {str(source.resolve())}
    with patch(
        "amussis.languages.dart.test_coverage.get_project_root",
        return_value=tmp_path,
    ):
        mapped = dart_cov.map_test_to_source(str(test_path), production)

    assert mapped == str(source.resolve())


def test_resolve_import_spec_handles_relative_import(tmp_path):
    test_file = tmp_path / "test" / "service_test.dart"
    source = tmp_path / "lib" / "service.dart"
    source.parent.mkdir(parents=True)
    source.write_text("class Service {}")
    test_file.parent.mkdir(parents=True)
    test_file.write_text("import '../lib/service.dart';")

    production = {str(source.resolve())}
    with patch(
        "amussis.languages.dart.test_coverage.get_project_root",
        return_value=tmp_path,
    ):
        resolved = dart_cov.resolve_import_spec(
            "../lib/service.dart", str(test_file), production
        )

    assert resolved == str(source.resolve())


def test_resolve_import_spec_resolves_bare_import_against_test_dir(tmp_path):
    test_file = tmp_path / "test" / "service_test.dart"
    helper = tmp_path / "test" / "helpers.dart"
    helper.parent.mkdir(parents=True)
    helper.write_text("int helper() => 1;")
    test_file.write_text("import 'helpers.dart';")

    production = {str(helper.resolve())}
    with patch(
        "amussis.languages.dart.test_coverage.get_project_root",
        return_value=tmp_path,
    ):
        resolved = dart_cov.resolve_import_spec(
            "helpers.dart", str(test_file), production
        )

    assert resolved == str(helper.resolve())


@pytest.mark.parametrize(
    ("spec", "expected_rel"),
    [
        ("helpers.dart", "test/helpers.dart"),
        ("./helpers.dart", "test/helpers.dart"),
        ("../lib/service.dart", "lib/service.dart"),
    ],
)
def test_resolve_import_spec_anchors_relative_path_to_runtime_root(
    tmp_path, spec, expected_rel
):
    root = tmp_path / "project"
    root.mkdir(parents=True, exist_ok=True)
    (root / "pubspec.yaml").write_text("name: app\n")
    helper = root / "test" / "helpers.dart"
    helper.parent.mkdir(parents=True)
    helper.write_text("int helper() => 1;")
    service = root / "lib" / "service.dart"
    service.parent.mkdir(parents=True)
    service.write_text("class Service {}")

    with runtime_scope(RuntimeContext(project_root=root)):
        resolved = dart_cov.resolve_import_spec(
            spec, "test/service_test.dart", {"test/helpers.dart", "lib/service.dart"}
        )

    assert resolved == expected_rel


@pytest.mark.parametrize("with_reader", [False, True])
def test_resolve_barrel_reexports_anchors_relative_filepath_to_runtime_root(
    tmp_path, with_reader
):
    root = tmp_path / "project"
    barrel = root / "lib" / "index.dart"
    barrel.parent.mkdir(parents=True)
    barrel.write_text("export 'foo.dart';\n")
    exported = root / "lib" / "foo.dart"
    exported.write_text("class Foo {}")
    production = {"lib/index.dart", "lib/foo.dart"}
    reader = (lambda _path: "export 'foo.dart';\n") if with_reader else None

    with runtime_scope(RuntimeContext(project_root=root)):
        resolved = dart_cov.resolve_barrel_reexports(
            "lib/index.dart", production, read_text_fn=reader
        )

    assert resolved == {"lib/foo.dart"}


def test_resolve_import_spec_falls_back_to_lib_for_bare_import(tmp_path):
    test_file = tmp_path / "test" / "service_test.dart"
    source = tmp_path / "lib" / "service.dart"
    source.parent.mkdir(parents=True)
    source.write_text("class Service {}")
    test_file.parent.mkdir(parents=True)
    test_file.write_text("import 'service.dart';")

    production = {str(source.resolve())}
    with patch(
        "amussis.languages.dart.test_coverage.get_project_root",
        return_value=tmp_path,
    ):
        resolved = dart_cov.resolve_import_spec(
            "service.dart", str(test_file), production
        )

    assert resolved == str(source.resolve())
