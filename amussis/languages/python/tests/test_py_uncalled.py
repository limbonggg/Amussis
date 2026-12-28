"""Tests for Python uncalled-function detector."""

from __future__ import annotations

from pathlib import Path

from amussis.languages.python.detectors.deps import build_dep_graph
from amussis.languages.python.detectors.uncalled import detect_uncalled_functions
from amussis.languages.python.tests._detector_helpers import graph_entry, write_source


def test_detects_uncalled_private_function(tmp_path: Path):
    """A _private function with zero callers should be detected."""
    f = write_source(
        tmp_path / "module.py",
        """\
def public():
    pass

def _dead_function():
    x = 1
    y = 2
    z = 3
    return x + y + z
""",
    )
    graph = {f: graph_entry()}
    entries, total = detect_uncalled_functions(tmp_path, graph)

    assert len(entries) == 1
    assert entries[0]["name"] == "_dead_function"
    assert entries[0]["loc"] >= 4


def test_called_within_same_file_not_detected(tmp_path: Path):
    """A _private function called within the same file should NOT be detected."""
    f = write_source(
        tmp_path / "module.py",
        """\
def _helper():
    x = 1
    y = 2
    z = 3
    return x + y + z

def main():
    return _helper()
""",
    )
    graph = {f: graph_entry()}
    entries, _ = detect_uncalled_functions(tmp_path, graph)

    assert entries == []


def test_imported_by_another_file_not_detected(tmp_path: Path):
    """A _private function imported by another file should NOT be detected."""
    target = write_source(
        tmp_path / "helpers.py",
        """\
def _useful_helper():
    x = 1
    y = 2
    z = 3
    return x + y + z
""",
    )
    consumer = write_source(
        tmp_path / "service.py",
        """\
from helpers import _useful_helper

def run():
    return _useful_helper()
""",
    )
    graph = {
        target: graph_entry(),
        consumer: graph_entry(imports={target}),
    }
    entries, _ = detect_uncalled_functions(tmp_path, graph)

    assert entries == []


def test_attribute_reference_not_detected(tmp_path: Path):
    """A _private function referenced via module._private_func should NOT be detected."""
    target = write_source(
        tmp_path / "helpers.py",
        """\
def _internal_impl():
    x = 1
    y = 2
    z = 3
    return x + y + z
""",
    )
    consumer = write_source(
        tmp_path / "service.py",
        """\
import helpers

def run():
    return helpers._internal_impl()
""",
    )
    graph = {
        target: graph_entry(),
        consumer: graph_entry(imports={target}),
    }
    entries, _ = detect_uncalled_functions(tmp_path, graph)

    assert entries == []


def test_dunder_not_detected(tmp_path: Path):
    """__dunder__ methods should NOT be detected even with zero callers."""
    f = write_source(
        tmp_path / "module.py",
        """\
def __custom_dunder__():
    x = 1
    y = 2
    z = 3
    return x + y + z
""",
    )
    graph = {f: graph_entry()}
    entries, _ = detect_uncalled_functions(tmp_path, graph)

    assert entries == []


def test_public_function_not_detected(tmp_path: Path):
    """Public functions (no underscore prefix) should NOT be detected — out of scope for MVP."""
    f = write_source(
        tmp_path / "module.py",
        """\
def orphan_public():
    x = 1
    y = 2
    z = 3
    return x + y + z
""",
    )
    graph = {f: graph_entry()}
    entries, _ = detect_uncalled_functions(tmp_path, graph)

    assert entries == []


def test_decorated_function_not_detected(tmp_path: Path):
    """Decorated functions should NOT be detected (could be registered via framework)."""
    f = write_source(
        tmp_path / "module.py",
        """\
import pytest

@pytest.fixture
def _helper():
    x = 1
    y = 2
    z = 3
    return x + y + z
""",
    )
    graph = {f: graph_entry()}
    entries, _ = detect_uncalled_functions(tmp_path, graph)

    assert entries == []


def test_test_file_skipped(tmp_path: Path):
    """Functions in test files should NOT be detected."""
    f = write_source(
        tmp_path / "tests" / "test_module.py",
        """\
def _test_helper():
    x = 1
    y = 2
    z = 3
    return x + y + z
""",
    )
    graph = {f: graph_entry()}
    entries, _ = detect_uncalled_functions(tmp_path, graph)

    assert entries == []


def test_entry_point_file_skipped(tmp_path: Path):
    """Functions in entry-point files (cli.py, __main__.py, etc.) should NOT be detected."""
    f = write_source(
        tmp_path / "cli.py",
        """\
def _setup():
    x = 1
    y = 2
    z = 3
    return x + y + z
""",
    )
    graph = {f: graph_entry()}
    entries, _ = detect_uncalled_functions(tmp_path, graph)

    assert entries == []


def test_trivial_function_not_detected(tmp_path: Path):
    """Functions with body <= 3 lines should NOT be detected (too trivial to flag)."""
    f = write_source(
        tmp_path / "module.py",
        """\
def _tiny():
    return 42
""",
    )
    graph = {f: graph_entry()}
    entries, _ = detect_uncalled_functions(tmp_path, graph)

    assert entries == []


def test_method_inside_class_not_detected(tmp_path: Path):
    """Methods inside classes should NOT be detected (top-level only)."""
    f = write_source(
        tmp_path / "module.py",
        """\
class MyClass:
    def _private_method(self):
        x = 1
        y = 2
        z = 3
        return x + y + z
""",
    )
    graph = {f: graph_entry()}
    entries, _ = detect_uncalled_functions(tmp_path, graph)

    assert entries == []


def test_multiple_files_cross_reference(tmp_path: Path):
    """A dead _private in file A should be detected even when file B has its own _privates."""
    file_a = write_source(
        tmp_path / "a.py",
        """\
def _dead_in_a():
    x = 1
    y = 2
    z = 3
    return x + y + z
""",
    )
    file_b = write_source(
        tmp_path / "b.py",
        """\
def _alive_in_b():
    x = 1
    y = 2
    z = 3
    return x + y + z

def caller():
    return _alive_in_b()
""",
    )
    graph = {
        file_a: graph_entry(),
        file_b: graph_entry(),
    }
    entries, _ = detect_uncalled_functions(tmp_path, graph)

    assert len(entries) == 1
    assert entries[0]["name"] == "_dead_in_a"


def test_reexported_via_alias_not_detected(tmp_path: Path):
    """A _private function re-exported via `from mod import _foo as foo` should NOT be detected."""
    impl = write_source(
        tmp_path / "internal.py",
        """\
def _real_implementation():
    x = 1
    y = 2
    z = 3
    return x + y + z
""",
    )
    barrel = write_source(
        tmp_path / "__init__.py",
        """\
from internal import _real_implementation as real_implementation
""",
    )
    graph = {
        impl: graph_entry(),
        barrel: graph_entry(imports={impl}),
    }
    entries, _ = detect_uncalled_functions(tmp_path, graph)

    assert entries == []


def test_self_scan_no_false_positives():
    """Run detector on the amussis codebase — known-used functions must not appear."""
    scan_root = Path(__file__).resolve().parents[3]
    graph = build_dep_graph(scan_root)
    entries, _ = detect_uncalled_functions(scan_root, graph)

    flagged_names = {e["name"] for e in entries}

    known_used = {
        "_safe_relpath",
        "_is_excluded_dir",
        "_find_source_files_cached",
        "collect_module_constants",
        "detect_star_import_no_all",
    }
    false_positives = flagged_names & known_used
    assert not false_positives, f"False positives on known-used functions: {false_positives}"

def test_denominator_counts_all_files_checked_not_candidates(tmp_path: Path):
    """Regression pin: the denominator is total files checked.

    Scoring's zone adjustment subtracts non-production *file* counts from the
    potential, so a function-level candidate count both mismatches units and
    can collapse the denominator — the detector then degrades scoring
    integrity instead of reporting a clean rate.
    """
    dead = write_source(
        tmp_path / "module.py",
        "def _dead():\n    x = 1\n    y = 2\n    return x + y\n",
    )
    clean = write_source(
        tmp_path / "clean.py",
        "def used():\n    return 2\n",
    )
    empty = write_source(tmp_path / "empty_mod.py", "x = 3\n")
    graph = {dead: graph_entry(), clean: graph_entry(), empty: graph_entry()}
    entries, total = detect_uncalled_functions(tmp_path, graph)

    assert total == 3
    assert len(entries) == 1

