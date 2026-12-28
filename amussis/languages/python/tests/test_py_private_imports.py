"""Tests for Python private-import detector."""

from __future__ import annotations

from pathlib import Path

from amussis.languages.python.detectors.private_imports import detect_private_imports
from amussis.languages.python.tests._detector_helpers import graph_entry, write_source


def test_detects_cross_module_private_import(tmp_path: Path):
    target = write_source(tmp_path / "shared_pkg" / "helpers.py", "VALUE = 1\n")
    source = write_source(
        tmp_path / "consumer_pkg" / "service.py",
        "from shared_pkg.helpers import _secret\n",
    )

    dep_graph = {
        source: graph_entry(imports={target}),
        target: graph_entry(),
    }
    entries, files_checked = detect_private_imports(dep_graph)

    assert files_checked == 2
    assert len(entries) == 1
    assert "_secret" in entries[0]["summary"]


def test_skips_test_file_private_import(tmp_path: Path):
    target = write_source(tmp_path / "pkg" / "helpers.py", "VALUE = 1\n")
    source = write_source(tmp_path / "tests" / "test_service.py", "from pkg.helpers import _secret\n")

    dep_graph = {
        source: graph_entry(imports={target}),
        target: graph_entry(),
    }
    entries, files_checked = detect_private_imports(dep_graph)

    assert files_checked == 1
    assert entries == []
