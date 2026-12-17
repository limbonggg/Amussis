"""C# structural complexity signals: comments, strings, and nested braces."""

from __future__ import annotations

import re
from pathlib import Path

from amussis.languages.csharp.phases import (
    CSHARP_COMPLEXITY_SIGNALS,
    _compute_long_methods,
    _compute_max_nesting,
    _compute_method_count,
)


def _read(path: Path) -> tuple[str, list[str]]:
    content = path.read_text(encoding="utf-8")
    return content, content.splitlines()


def test_nesting_ignores_braces_in_comments_and_strings(tmp_path):
    source = tmp_path / "Comments.cs"
    source.write_text(
        "// {{{{{{{{{{\n"
        "/* {{{{{{{{{{ */\n"
        'var text = "{{{{{{{{{{";\n'
        'var verbatim = @"{{{{{{{{{{";\n'
        "class C {\n"
        "    void M() {\n"
        "        if (true) { }\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )

    content, lines = _read(source)
    assert _compute_max_nesting(content, lines) is None


def test_nesting_counts_real_nested_braces(tmp_path):
    source = tmp_path / "Nested.cs"
    nested = "".join("    " * index + "if (true) {\n" for index in range(1, 10))
    closes = "".join("    " * index + "}\n" for index in range(9, 0, -1))
    source.write_text(
        "class C {\n    void M() {\n" + nested + closes + "    }\n}\n",
        encoding="utf-8",
    )

    content, lines = _read(source)
    assert _compute_max_nesting(content, lines) == (11, "nesting depth 11")


def test_method_count_ignores_comments_and_strings(tmp_path):
    source = tmp_path / "Methods.cs"
    methods = "".join(
        f"    public void M{index}() {{ if (true) {{ }} }}\n" for index in range(21)
    )
    source.write_text(
        "class C {\n"
        "    // public void FakeComment() { }\n"
        "    /* public void FakeBlock() { } */\n"
        '    string fake = "public void FakeString() { }";\n'
        + methods
        + "}\n",
        encoding="utf-8",
    )

    content, lines = _read(source)
    assert _compute_method_count(content, lines) == (21, "21 methods")


def test_method_count_threshold_ignores_commented_methods(tmp_path):
    source = tmp_path / "BelowThreshold.cs"
    methods = "".join(
        f"    public void M{index}() {{ }}\n" for index in range(20)
    )
    source.write_text(
        "class C {\n"
        "    // public void FakeA() { }\n"
        "    /* public void FakeB() { } */\n"
        + methods
        + "}\n",
        encoding="utf-8",
    )

    content, lines = _read(source)
    assert _compute_method_count(content, lines) is None


def test_long_method_uses_matching_brace_across_nested_blocks(tmp_path):
    source = tmp_path / "Long.cs"
    assignments = "".join(
        f"            var value{index} = {index};\n" for index in range(58)
    )
    source.write_text(
        "class C {\n"
        "    public void Long() {\n"
        "        if (true) {\n"
        + assignments
        + "        }\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )

    content, lines = _read(source)
    assert _compute_long_methods(content, lines) == (1, "1 long methods")


def test_expression_bodied_method_is_not_a_long_brace_method(tmp_path):
    source = tmp_path / "ExpressionBodied.cs"
    properties = "".join(
        f"        P{index} = {index},\n" for index in range(60)
    )
    source.write_text(
        "class C {\n"
        "    public Foo Build() => new Foo {\n"
        + properties
        + "    };\n"
        "}\n",
        encoding="utf-8",
    )

    content, lines = _read(source)
    assert _compute_long_methods(content, lines) is None


def test_import_count_excludes_using_statements_and_non_directives(tmp_path):
    source = tmp_path / "Usings.cs"
    directives = "".join(
        f"using Namespace{index};\n" for index in range(18)
    )
    source.write_text(
        "// using Commented.Out;\n"
        "/* using Block.Commented; */\n"
        'var text = "using String.Literal;";\n'
        "global using System.Text;\n"
        "using static System.Math;\n"
        "using Alias = Foo.Bar;\n"
        "using (var stream = Open()) {\n"
        "}\n"
        "using var resource = Open();\n"
        + directives,
        encoding="utf-8",
    )

    content = source.read_text(encoding="utf-8")
    imports_signal = next(
        signal for signal in CSHARP_COMPLEXITY_SIGNALS if signal.name == "imports"
    )
    assert len(re.findall(imports_signal.pattern, content, re.MULTILINE)) == 21
