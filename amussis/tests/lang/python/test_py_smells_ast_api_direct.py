"""Behavioural tests for the Python AST smell detector modules.

The package itself is namespace-only (no re-exports) so callers import the
detectors from ``_dispatch`` / ``_source_detectors``. These tests drive each
detector with real source and assert the findings it records, so a detector
that is deleted, mis-registered or wired to the wrong smell key fails here.
"""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from amussis.languages.python.detectors.smells_ast._dispatch import (
    detect_ast_smells,
)
from amussis.languages.python.detectors.smells_ast._source_detectors import (
    collect_module_constants,
    detect_duplicate_constants,
    detect_star_import_no_all,
    detect_vestigial_parameter,
)

smells_ast_pkg = importlib.import_module("amussis.languages.python.detectors.smells_ast")


def test_smells_ast_package_is_namespace_only():
    assert not hasattr(smells_ast_pkg, "__all__")
    assert not hasattr(smells_ast_pkg, "detect_ast_smells")


def test_smells_ast_legacy_exports_are_unavailable_on_package():
    assert not hasattr(smells_ast_pkg, "_detect_dead_functions")
    with pytest.raises(AttributeError):
        _ = smells_ast_pkg._detect_dead_functions


# ---------------------------------------------------------------------------
# detect_ast_smells — registry dispatch
# ---------------------------------------------------------------------------

def test_detect_ast_smells_dispatches_node_and_tree_detectors() -> None:
    """One call must exercise both the node and the tree detector registries."""
    source = (
        "import subprocess\n"
        "\n"
        "\n"
        "def run(cmd):\n"
        "    return subprocess.run(cmd)\n"
        "\n"
        "\n"
        "def boom():\n"
        "    try:\n"
        "        return 1\n"
        "    except ValueError:\n"
        "        pass\n"
    )
    counts: dict[str, list] = {}

    detect_ast_smells("m.py", source, counts)

    assert [entry["line"] for entry in counts["subprocess_no_timeout"]] == [5]
    assert counts["subprocess_no_timeout"][0]["content"] == (
        "subprocess.run() without timeout"
    )
    assert [entry["line"] for entry in counts["silent_except"]] == [11]


def test_detect_ast_smells_records_nothing_for_clean_source() -> None:
    counts: dict[str, list] = {}

    detect_ast_smells("clean.py", "def add(a, b):\n    return a + b\n", counts)

    assert counts == {}


# ---------------------------------------------------------------------------
# collect_module_constants + detect_duplicate_constants
# ---------------------------------------------------------------------------

def test_duplicate_constants_flags_both_sides_of_a_cross_file_copy() -> None:
    """The bug class: a copied constant is invisible to a single-file check."""
    constants: dict[tuple[str, str], list[tuple[str, int]]] = {}
    collect_module_constants("a.py", 'API_KEY = "same"\nTIMEOUT = 30\n', constants)
    collect_module_constants("b.py", 'API_KEY = "same"\n', constants)
    counts: dict[str, list] = {"duplicate_constant": []}

    detect_duplicate_constants(constants, counts)

    flagged = {(entry["file"], entry["line"]) for entry in counts["duplicate_constant"]}
    assert flagged == {("a.py", 1), ("b.py", 1)}
    assert "TIMEOUT" not in str(counts["duplicate_constant"])


def test_duplicate_constants_ignores_constants_defined_once() -> None:
    constants: dict[tuple[str, str], list[tuple[str, int]]] = {}
    collect_module_constants("a.py", "TIMEOUT = 30\n", constants)
    counts: dict[str, list] = {"duplicate_constant": []}

    detect_duplicate_constants(constants, counts)

    assert counts["duplicate_constant"] == []


# ---------------------------------------------------------------------------
# detect_star_import_no_all
# ---------------------------------------------------------------------------

def test_star_import_flags_a_target_module_without_all(tmp_path: Path) -> None:
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("")
    (tmp_path / "pkg" / "no_all.py").write_text("X = 1\n")
    counts: dict[str, list] = {"star_import_no_all": []}

    detect_star_import_no_all("m.py", "from pkg.no_all import *\n", tmp_path, counts)

    assert [entry["content"] for entry in counts["star_import_no_all"]] == [
        "from pkg.no_all import * (target has no __all__)"
    ]


def test_star_import_accepts_a_target_module_that_declares_all(
    tmp_path: Path,
) -> None:
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "__init__.py").write_text("")
    (tmp_path / "pkg" / "with_all.py").write_text("__all__ = ['X']\nX = 1\n")
    counts: dict[str, list] = {"star_import_no_all": []}

    detect_star_import_no_all("m.py", "from pkg.with_all import *\n", tmp_path, counts)

    assert counts["star_import_no_all"] == []


# ---------------------------------------------------------------------------
# detect_vestigial_parameter
# ---------------------------------------------------------------------------

def test_vestigial_parameter_flags_a_parameter_marked_unused() -> None:
    lines = ["def f(old_arg):  # unused", "    return 1"]
    counts: dict[str, list] = {"vestigial_parameter": []}

    detect_vestigial_parameter("m.py", "\n".join(lines) + "\n", lines, counts)

    assert [entry["line"] for entry in counts["vestigial_parameter"]] == [1]
    assert counts["vestigial_parameter"][0]["content"] == "f(): # unused"


def test_vestigial_parameter_ignores_an_ordinary_parameter() -> None:
    lines = ["def f(x):", "    return x"]
    counts: dict[str, list] = {"vestigial_parameter": []}

    detect_vestigial_parameter("m.py", "\n".join(lines) + "\n", lines, counts)

    assert counts["vestigial_parameter"] == []
