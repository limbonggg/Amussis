"""Tests for GDScript extraction."""

from __future__ import annotations

from amussis.languages.gdscript.extractors import extract_gdscript_functions


def test_extract_gdscript_function_after_blank_lines_starts_at_declaration(tmp_path):
    source = tmp_path / "player.gd"
    source.write_text(
        "func first():\n"
        "    pass\n"
        "\n"
        "\n"
        "func second():\n"
        "    pass\n"
    )

    functions = extract_gdscript_functions(str(source))

    by_name = {function.name: function for function in functions}
    assert by_name["second"].line == 5
    assert by_name["second"].body.startswith("func second")


def test_extract_gdscript_tab_indented_function_keeps_its_body(tmp_path):
    source = tmp_path / "player.gd"
    source.write_text(
        "class_name Player\n"
        "\n"
        "\n"
        "\tfunc _ready():\n"
        "\t\tvar speed := 1\n"
        "\t\tprint(speed)\n"
        "\n"
        "\tfunc _process(delta):\n"
        "\t\tpass\n"
    )

    functions = extract_gdscript_functions(str(source))

    by_name = {function.name: function for function in functions}
    assert by_name["_ready"].line == 4
    assert "print(speed)" in by_name["_ready"].body
    assert "_process" not in by_name["_ready"].body
    assert by_name["_process"].line == 8
    assert "pass" in by_name["_process"].body
