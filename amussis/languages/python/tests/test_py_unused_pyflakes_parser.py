"""Real pyflakes report lines must parse to their real file, line and column.

The fallback matched the filename greedily, so pyflakes 4.1 output
``src/app.py:1:1: 'os' imported but unused`` parsed as
``file="src/app.py:1", line=1`` and the variable form as
``file="src/vars.py:2", line=5``. The wrong path defeats exclusion matching,
and the ``__init__.py`` suffix check no longer matches, so a re-export was
reported as dead code.

The 4.1 lines below are actual stdout of ``python -m pyflakes src``. The
pre-2.2 spelling is ``path:line: message`` and the 2.2-2.4 spelling is
``path:line:col message`` (column, no trailing colon); both are still
accepted.
"""

from __future__ import annotations

import pytest

from amussis.languages.python.detectors.unused import _parse_pyflakes_lines

# Verbatim pyflakes 4.1.0 output. The undefined name and the ``__init__.py``
# re-export stay in the fixture because the parser must not turn them into
# entries.
PYFLAKES_4_1_OUTPUT = [
    "src/relmod.py:1:1: '.sibling' imported but unused",
    "src/undef.py:2:12: undefined name 'missing_name'",
    "src/__init__.py:1:1: '.mod.thing' imported but unused",
    "src/vars.py:2:5: local variable 'x' is assigned to but never used",
    "src/app.py:1:1: 'os' imported but unused",
]


def _parse(lines: list[str], category: str = "all") -> list[dict]:
    return _parse_pyflakes_lines(lines, category=category)


def _entry(file: str, line: int, col: int, name: str, category: str) -> dict:
    return {
        "file": file,
        "line": line,
        "col": col,
        "name": name,
        "category": category,
    }


def test_the_real_import_line_keeps_its_file_and_column():
    assert _parse([PYFLAKES_4_1_OUTPUT[4]], category="imports") == [
        _entry("src/app.py", 1, 1, "os", "imports")
    ]


def test_the_real_variable_line_keeps_its_file_line_and_column():
    assert _parse([PYFLAKES_4_1_OUTPUT[3]], category="vars") == [
        _entry("src/vars.py", 2, 5, "x", "vars")
    ]


def test_the_whole_report_parses_with_the_init_reexport_suppressed():
    """The undefined name is not an entry and the re-export is suppressed."""
    assert _parse(PYFLAKES_4_1_OUTPUT) == [
        _entry("src/relmod.py", 1, 1, ".sibling", "imports"),
        _entry("src/vars.py", 2, 5, "x", "vars"),
        _entry("src/app.py", 1, 1, "os", "imports"),
    ]


def test_a_non_unused_diagnostic_is_not_an_entry_in_any_category():
    line = PYFLAKES_4_1_OUTPUT[1]

    assert _parse([line]) == []
    assert _parse([line], category="imports") == []
    assert _parse([line], category="vars") == []


def test_a_path_containing_a_colon_and_digits_keeps_its_location():
    """The path backs off until the trailing message makes the split valid."""
    line = "src/a:1:2/b.py:3:4: 'x' imported but unused"

    assert _parse([line]) == [_entry("src/a:1:2/b.py", 3, 4, "x", "imports")]


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (
            "src/app.py:1: 'os' imported but unused",
            _entry("src/app.py", 1, 0, "os", "imports"),
        ),
        (
            "src/vars.py:2: local variable 'x' is assigned to but never used",
            _entry("src/vars.py", 2, 0, "x", "vars"),
        ),
    ],
)
def test_a_legacy_location_without_a_column_parses_as_column_zero(line, expected):
    assert _parse([line]) == [expected]


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (
            "src/app.py:1:1 'os' imported but unused",
            _entry("src/app.py", 1, 1, "os", "imports"),
        ),
        (
            "src/vars.py:2:5 local variable 'x' is assigned to but never used",
            _entry("src/vars.py", 2, 5, "x", "vars"),
        ),
    ],
)
def test_a_pre_2_5_location_without_a_trailing_colon_keeps_its_column(
    line, expected
):
    assert _parse([line]) == [expected]


@pytest.mark.parametrize(
    ("line", "expected_file"),
    [
        (
            "/home/dev/proj/src/app.py:3:1: 'os' imported but unused",
            "/home/dev/proj/src/app.py",
        ),
        (
            "C:\\repo\\src\\app.py:3:1: 'os' imported but unused",
            "C:\\repo\\src\\app.py",
        ),
        (
            "C:/repo/src/app.py:3:1: 'os' imported but unused",
            "C:/repo/src/app.py",
        ),
    ],
)
def test_absolute_and_windows_paths_keep_their_spelling(line, expected_file):
    """A drive letter's colon must not be taken for the location separator."""
    assert _parse([line]) == [_entry(expected_file, 3, 1, "os", "imports")]


def test_the_category_filter_reads_the_message_not_the_position():
    import_line = PYFLAKES_4_1_OUTPUT[4]
    var_line = PYFLAKES_4_1_OUTPUT[3]

    assert _parse([import_line], category="vars") == []
    assert _parse([var_line], category="imports") == []
