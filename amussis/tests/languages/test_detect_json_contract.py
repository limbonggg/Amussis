"""Contract tests for the canonical ``detect --json`` payload shape.

The detector JSON payloads diverged per language: Python's ``detect deps
--json`` carried a file count and nothing else, Python's ``detect cycles
--json`` carried the list under ``cycles``, while the framework commands
carried ``count`` + ``entries``. These tests pin ONE shape for the
deps/cycles payloads of the commands this slice owns, and pin that ``--top``
is honoured (with the CLI parser's default) instead of a hardcoded row
limit.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.languages._framework.commands.registry as registry_cmd_mod
import amussis.languages.python.commands as py_commands
from amussis.app.cli_support.parser import create_parser


@pytest.fixture(scope="module")
def detect_top_default() -> int:
    """The ``--top`` default the CLI parser declares for ``detect``."""
    parser = create_parser(langs=["python"], detector_names=["deps"])
    return parser.parse_args(["detect", "deps"]).top


def _two_file_graph(root: Path) -> dict[str, dict]:
    """``a.py`` imports ``b.py``; ``b.py`` is the most imported file."""
    file_a = str((root / "a.py").resolve())
    file_b = str((root / "b.py").resolve())
    return {
        file_a: {
            "imports": {file_b},
            "importers": set(),
            "import_count": 1,
            "importer_count": 0,
        },
        file_b: {
            "imports": set(),
            "importers": {file_a},
            "import_count": 0,
            "importer_count": 1,
        },
    }


def _chain_graph(root: Path, count: int) -> dict[str, dict]:
    """``count`` files where each file imports the next one."""
    files = [str((root / f"mod{index}.py").resolve()) for index in range(count)]
    graph: dict[str, dict] = {}
    for index, filepath in enumerate(files):
        imports = set(files[index + 1 : index + 2])
        importers = set(files[index - 1 : index])
        graph[filepath] = {
            "imports": imports,
            "importers": importers,
            "import_count": len(imports),
            "importer_count": len(importers),
        }
    return graph


def _cycles(root: Path, count: int) -> list[dict]:
    return [
        {
            "length": 2,
            "files": [
                str((root / f"cycle{index}_a.py").resolve()),
                str((root / f"cycle{index}_b.py").resolve()),
            ],
        }
        for index in range(count)
    ]


def test_python_deps_json_payload_uses_canonical_envelope(
    monkeypatch, capsys, tmp_path, set_project_root
) -> None:
    """``detect deps --json`` emits ``count`` + ``entries``, not a bare count."""
    graph = _two_file_graph(tmp_path)
    monkeypatch.setattr(
        py_commands.deps_detector_mod, "build_dep_graph", lambda _path: graph
    )

    py_commands.cmd_deps(SimpleNamespace(path=str(tmp_path), json=True, top=20))

    payload = json.loads(capsys.readouterr().out)
    assert "count" in payload
    assert "entries" in payload
    assert payload["count"] == len(payload["entries"]) == 2
    # Legacy alias: the payload used to carry the file count and nothing else.
    assert payload["files"] == payload["count"]
    most_imported, least_imported = payload["entries"]
    assert most_imported == {
        "file": "b.py",
        "import_count": 0,
        "importer_count": 1,
        "imports": [],
    }
    assert least_imported == {
        "file": "a.py",
        "import_count": 1,
        "importer_count": 0,
        "imports": ["b.py"],
    }


def test_python_cycles_json_payload_uses_canonical_envelope(
    monkeypatch, capsys, tmp_path, set_project_root
) -> None:
    """``detect cycles --json`` emits ``count`` + ``entries``."""
    cycles = _cycles(tmp_path, 1)
    monkeypatch.setattr(
        py_commands.deps_detector_mod, "build_dep_graph", lambda _path: {}
    )
    monkeypatch.setattr(
        py_commands.graph_detector_mod, "detect_cycles", lambda _graph: (cycles, 1)
    )

    py_commands.cmd_cycles(SimpleNamespace(path=str(tmp_path), json=True, top=20))

    payload = json.loads(capsys.readouterr().out)
    assert payload["count"] == len(payload["entries"]) == 1
    assert payload["entries"] == cycles
    # Legacy alias of "entries": the payload used to carry the cycles here.
    assert payload["cycles"] == payload["entries"]


def test_framework_deps_json_payload_uses_canonical_envelope(
    monkeypatch, capsys, tmp_path, set_project_root
) -> None:
    """The framework's ``detect deps --json`` keeps the same envelope."""
    graph = _two_file_graph(tmp_path)
    cmd = registry_cmd_mod.make_cmd_deps(
        build_dep_graph_fn=lambda _path: graph,
        empty_message="No dependencies",
        import_count_label="Imports",
        top_imports_label="Top imports",
    )

    cmd(SimpleNamespace(path=str(tmp_path), json=True, top=20))

    payload = json.loads(capsys.readouterr().out)
    assert payload["count"] == len(payload["entries"]) == 2
    assert set(payload["entries"][0]) == {
        "file",
        "import_count",
        "importer_count",
        "imports",
    }


def test_framework_cycles_json_payload_uses_canonical_envelope(
    monkeypatch, capsys, tmp_path, set_project_root
) -> None:
    """The framework's ``detect cycles --json`` keeps the same envelope."""
    cycles = _cycles(tmp_path, 1)
    monkeypatch.setattr(
        registry_cmd_mod, "detect_cycles", lambda _graph: (cycles, 1)
    )
    cmd = registry_cmd_mod.make_cmd_cycles(build_dep_graph_fn=lambda _path: {})

    cmd(SimpleNamespace(path=str(tmp_path), json=True, top=20))

    payload = json.loads(capsys.readouterr().out)
    assert payload["count"] == len(payload["entries"]) == 1
    assert payload["entries"] == cycles


def test_python_and_framework_deps_entries_share_one_shape(
    monkeypatch, capsys, tmp_path, set_project_root
) -> None:
    """The same command name yields the same entry keys for every language."""
    graph = _two_file_graph(tmp_path)
    monkeypatch.setattr(
        py_commands.deps_detector_mod, "build_dep_graph", lambda _path: graph
    )
    py_commands.cmd_deps(SimpleNamespace(path=str(tmp_path), json=True, top=20))
    python_payload = json.loads(capsys.readouterr().out)

    cmd = registry_cmd_mod.make_cmd_deps(
        build_dep_graph_fn=lambda _path: graph,
        empty_message="No dependencies",
        import_count_label="Imports",
        top_imports_label="Top imports",
    )
    cmd(SimpleNamespace(path=str(tmp_path), json=True, top=20))
    framework_payload = json.loads(capsys.readouterr().out)

    assert {"count", "entries"} <= set(python_payload)
    assert {"count", "entries"} <= set(framework_payload)
    assert set(python_payload["entries"][0]) == set(framework_payload["entries"][0])


def test_python_deps_rows_follow_top(
    monkeypatch, capsys, tmp_path, set_project_root
) -> None:
    """``--top N`` shows N rows."""
    monkeypatch.setattr(
        py_commands.deps_detector_mod,
        "build_dep_graph",
        lambda _path: _chain_graph(tmp_path, 5),
    )

    py_commands.cmd_deps(SimpleNamespace(path=str(tmp_path), json=False, top=2))

    rows = [line for line in capsys.readouterr().out.splitlines() if "importers" in line]
    assert len(rows) == 2


def test_python_deps_rows_default_to_the_parser_top(
    monkeypatch, capsys, tmp_path, set_project_root, detect_top_default
) -> None:
    """Without a ``top`` attribute the rows fall back to the parser default."""
    monkeypatch.setattr(
        py_commands.deps_detector_mod,
        "build_dep_graph",
        lambda _path: _chain_graph(tmp_path, detect_top_default + 5),
    )

    py_commands.cmd_deps(SimpleNamespace(path=str(tmp_path), json=False))

    rows = [line for line in capsys.readouterr().out.splitlines() if "importers" in line]
    assert len(rows) == detect_top_default


def test_python_cycles_rows_follow_top(
    monkeypatch, capsys, tmp_path, set_project_root
) -> None:
    """``--top N`` shows N cycles."""
    monkeypatch.setattr(
        py_commands.deps_detector_mod, "build_dep_graph", lambda _path: {}
    )
    monkeypatch.setattr(
        py_commands.graph_detector_mod,
        "detect_cycles",
        lambda _graph: (_cycles(tmp_path, 3), 3),
    )

    py_commands.cmd_cycles(SimpleNamespace(path=str(tmp_path), json=False, top=1))

    rows = [
        line for line in capsys.readouterr().out.splitlines() if line.strip().startswith("[")
    ]
    assert len(rows) == 1


def test_framework_deps_table_rows_follow_top(
    monkeypatch, tmp_path, set_project_root
) -> None:
    """The framework's deps table shows N rows for ``--top N``."""
    captured: list[list[list[str]]] = []
    monkeypatch.setattr(
        registry_cmd_mod,
        "print_table",
        lambda _columns, rows, _widths: captured.append(rows),
    )
    cmd = registry_cmd_mod.make_cmd_deps(
        build_dep_graph_fn=lambda _path: _chain_graph(tmp_path, 5),
        empty_message="No dependencies",
        import_count_label="Imports",
        top_imports_label="Top imports",
    )

    cmd(SimpleNamespace(path=str(tmp_path), json=False, top=2))

    assert len(captured[-1]) == 2


def test_framework_cycles_table_rows_follow_top(
    monkeypatch, tmp_path, set_project_root
) -> None:
    """The framework's cycles table shows N rows for ``--top N``."""
    captured: list[list[list[str]]] = []
    monkeypatch.setattr(
        registry_cmd_mod,
        "print_table",
        lambda _columns, rows, _widths: captured.append(rows),
    )
    monkeypatch.setattr(
        registry_cmd_mod, "detect_cycles", lambda _graph: (_cycles(tmp_path, 3), 3)
    )
    cmd = registry_cmd_mod.make_cmd_cycles(build_dep_graph_fn=lambda _path: {})

    cmd(SimpleNamespace(path=str(tmp_path), json=False, top=1))

    assert len(captured[-1]) == 1


def test_python_deps_json_payload_is_not_truncated_by_top(
    monkeypatch, capsys, tmp_path, set_project_root, detect_top_default
) -> None:
    """``--top`` is a display limit; the machine payload keeps every file.

    Truncating the JSON would silently drop rows from a script's input and
    would make ``count`` disagree with the file count the human header
    prints.
    """
    monkeypatch.setattr(
        py_commands.deps_detector_mod,
        "build_dep_graph",
        lambda _path: _chain_graph(tmp_path, detect_top_default + 5),
    )

    py_commands.cmd_deps(SimpleNamespace(path=str(tmp_path), json=True, top=2))

    payload = json.loads(capsys.readouterr().out)
    assert payload["count"] == len(payload["entries"]) == detect_top_default + 5


def test_framework_deps_json_payload_is_not_truncated_by_top(
    monkeypatch, capsys, tmp_path, set_project_root, detect_top_default
) -> None:
    """The framework's machine payload keeps every file, like Python's."""
    monkeypatch.setattr(
        registry_cmd_mod, "print_table", lambda *_args, **_kwargs: None
    )
    cmd = registry_cmd_mod.make_cmd_deps(
        build_dep_graph_fn=lambda _path: _chain_graph(tmp_path, detect_top_default + 5),
        empty_message="No dependencies",
        import_count_label="Imports",
        top_imports_label="Top imports",
    )

    cmd(SimpleNamespace(path=str(tmp_path), json=True, top=2))

    payload = json.loads(capsys.readouterr().out)
    assert payload["count"] == len(payload["entries"]) == detect_top_default + 5
