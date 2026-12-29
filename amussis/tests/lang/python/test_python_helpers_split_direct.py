"""Direct tests for split Python language helper module."""

from __future__ import annotations

from pathlib import Path

import amussis.languages.python._helpers as python_helpers_mod
from amussis.languages.python.detectors.mutable_state_scan import (
    detect_global_mutable_config,
)
from amussis.tests.lang._split_direct_support import stub_discovered_functions


def test_py_extract_functions_aggregates_from_discovered_files(monkeypatch) -> None:
    stub_discovered_functions(
        monkeypatch,
        python_helpers_mod,
        find_attr="find_py_files",
        extract_attr="extract_py_functions",
        files=["src/a.py", "src/b.py"],
    )

    functions = python_helpers_mod.py_extract_functions(Path("."))
    assert [fn.name for fn in functions] == ["fn-a", "fn-b"]


def test_scan_root_from_files_handles_common_missing_and_invalid_sets(tmp_path) -> None:
    assert python_helpers_mod.scan_root_from_files(["README.md", "docs/index.txt"]) is None

    (tmp_path / "src").mkdir(parents=True, exist_ok=True)
    (tmp_path / "tests").mkdir(parents=True, exist_ok=True)
    root = python_helpers_mod.scan_root_from_files([
        str((tmp_path / "src" / "a.py").resolve()),
        str((tmp_path / "src" / "b.py").resolve()),
        str((tmp_path / "tests" / "test_a.py").resolve()),
    ])
    assert root == tmp_path

    assert python_helpers_mod.scan_root_from_files(["src/a.py", "/tmp/project/src/b.py"]) is None


def test_global_mutable_config_ignores_variadic_parameter_shadowing(tmp_path) -> None:
    (tmp_path / "mod.py").write_text(
        "state = []\n"
        "kwargs = {}\n"
        "\n"
        "def mutate(*state, **kwargs):\n"
        "    state.append(1)\n"
        "    kwargs['x'] = 1\n",
        encoding="utf-8",
    )

    entries, _ = detect_global_mutable_config(tmp_path)

    assert entries == []
