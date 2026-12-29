"""Tests for Rust function extraction."""

from __future__ import annotations

from amussis.languages.rust.extractors import (
    extract_functions,
    extract_rust_functions,
    normalize_rust_body,
)
from amussis.tests.lang.common._source_writer import write_source as _write


def test_extract_rust_functions_fallback_handles_methods_and_free_functions(tmp_path):
    filepath = _write(
        tmp_path,
        "src/lib.rs",
        """
pub struct Service;

impl Service {
    pub fn run(&self, name: &str) -> String {
        println!("debug {}", name);
        format!("hi {}", name)
    }
}

pub fn helper() -> i32 {
    1 + 1
}
""",
    )
    functions = extract_rust_functions(filepath)
    names = {function.name for function in functions}
    assert names == {"run", "helper"}


def test_extract_functions_falls_back_without_tree_sitter(monkeypatch, tmp_path):
    _write(
        tmp_path,
        "Cargo.toml",
        '[package]\nname = "demo"\nversion = "0.1.0"\nedition = "2021"\n',
    )
    _write(
        tmp_path,
        "src/lib.rs",
        """
pub fn add(a: i32, b: i32) -> i32 {
    a + b
}
""",
    )
    monkeypatch.setattr("amussis.languages.rust.extractors.is_available", lambda: False)
    functions = extract_functions(tmp_path)
    assert [function.name for function in functions] == ["add"]


def test_extract_rust_functions_ignores_block_comment_braces(tmp_path):
    filepath = _write(
        tmp_path,
        "src/lib.rs",
        """
pub fn comment_braces() {
    /* unbalanced } }} braces */
    let value = 1;
}
""",
    )

    functions = extract_rust_functions(filepath)

    assert [function.name for function in functions] == ["comment_braces"]
    assert "let value = 1;" in functions[0].body


def test_extract_rust_functions_ignores_nested_block_comment_braces(tmp_path):
    filepath = _write(
        tmp_path,
        "src/lib.rs",
        """
pub fn nested_comment() {
    /* outer {
       /* inner } */
       still outer }
     */
    let value = 1;
}
""",
    )

    functions = extract_rust_functions(filepath)

    assert [function.name for function in functions] == ["nested_comment"]
    assert "let value = 1;" in functions[0].body


def test_normalize_rust_body_strips_comments_and_logging():
    body = """
pub fn run() {
    // comment
    println!("debug");
    let value = 1;
    value + 1
}
"""
    normalized = normalize_rust_body(body)
    assert "// comment" not in normalized
    assert "println!" not in normalized
    assert "let value = 1;" in normalized


def test_extract_rust_functions_ignores_blank_lines_before_declaration(tmp_path):
    filepath = _write(
        tmp_path,
        "src/lib.rs",
        "\n"
        "\n"
        "pub fn late() -> i32 {\n"
        "    let first = 1;\n"
        "    let second = 2;\n"
        "    first + second\n"
        "}\n",
    )

    functions = extract_rust_functions(filepath)

    assert [function.name for function in functions] == ["late"]
    assert functions[0].line == 3
    assert functions[0].body.startswith("pub fn late")


def test_extract_rust_functions_accepts_non_newline_vertical_whitespace(tmp_path):
    filepath = _write(
        tmp_path,
        "src/lib.rs",
        "\x0cpub fn indented() -> i32 {\n"
        "    let first = 1;\n"
        "    let second = 2;\n"
        "    first + second\n"
        "}\n",
    )

    functions = extract_rust_functions(filepath)

    assert [function.name for function in functions] == ["indented"]
    assert functions[0].line == 1


def test_extract_rust_functions_handles_block_comment_adjacent_to_brace(tmp_path):
    filepath = _write(
        tmp_path,
        "src/lib.rs",
        "pub fn adjacent() {\n"
        "    let value = 1;\n"
        "    /* note */}\n",
    )

    functions = extract_rust_functions(filepath)

    assert [function.name for function in functions] == ["adjacent"]
    assert "let value = 1;" in functions[0].body
