"""Tests for Dart extraction."""

from __future__ import annotations

from amussis.languages.dart.extractors import extract_dart_functions


def test_extract_dart_function_ignores_comment_braces(tmp_path):
    source = tmp_path / "lib" / "app.dart"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        """
bool validate(Input input) {
  /* unbalanced } }} braces */
  return input.isValid();
}
"""
    )

    functions = extract_dart_functions(str(source))

    assert [fn.name for fn in functions] == ["validate"]
    assert "input.isValid()" in functions[0].body


def test_extract_dart_function_with_same_line_annotation(tmp_path):
    source = tmp_path / "lib" / "app.dart"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        "@override void f() {}\n"
        '@JsonKey(name: "x") int h() => 1;\n'
        "@override\n"
        "void g() {}\n"
    )

    functions = extract_dart_functions(str(source))

    assert [fn.name for fn in functions] == ["f", "h", "g"]


def test_extract_dart_function_with_nested_and_generic_annotations(tmp_path):
    source = tmp_path / "lib" / "app.dart"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        "@Foo(Bar()) void nested() {}\n"
        "@JsonKey(converters: [Conv()]) int converted() => 1;\n"
        "@Typed<int>() void generic() {}\n"
    )

    functions = extract_dart_functions(str(source))

    by_name = {fn.name: fn for fn in functions}
    assert list(by_name) == ["nested", "converted", "generic"]
    assert by_name["nested"].line == 1
    assert "void nested()" in by_name["nested"].body
    assert by_name["converted"].line == 2
    assert "int converted() => 1;" in by_name["converted"].body
    assert by_name["generic"].line == 3
    assert "void generic()" in by_name["generic"].body


def test_extract_dart_function_after_blank_lines_starts_at_declaration(tmp_path):
    source = tmp_path / "lib" / "app.dart"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(
        "int first() {\n"
        "  return 1;\n"
        "}\n"
        "\n"
        "\n"
        "int second() {\n"
        "  return 2;\n"
        "}\n"
    )

    functions = extract_dart_functions(str(source))

    by_name = {function.name: function for function in functions}
    assert by_name["second"].line == 6
    assert by_name["second"].body.startswith("int second")
    assert "return 2;" in by_name["second"].body
