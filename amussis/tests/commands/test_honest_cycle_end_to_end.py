"""The documented honest cycle, end to end, with zero force flags.

``scan -> next -> fix code -> resolve --confirm -> rescan``: the rescan
corroborates the manual resolution (``scan_corroborated``, not a bare
attestation) and the queue stops serving the item. The finding is a
built-in AST smell, so the cycle needs no optional external tool.
"""

from __future__ import annotations

import json
from pathlib import Path

from amussis import state as state_mod
from amussis.tests._cli_harness import invoke_cli, state_file, write_tree

_DEFECTIVE_SOURCE = (
    "def compute(value):\n"
    "    return value + 1\n"
    "    value = value - 1\n"
    "    return value\n"
)

_FIXED_SOURCE = "def compute(value):\n    return value + 1\n"

_NOTE = (
    "Removed the statements after the unconditional return; every path "
    "now returns value + 1."
)


def _write_project(root: Path) -> Path:
    return write_tree(
        root,
        {
            "pyproject.toml": (
                "[project]\n"
                'name = "honest-cycle"\n'
                'version = "0.1.0"\n'
                'requires-python = ">=3.11"\n'
            ),
            "src/app.py": _DEFECTIVE_SOURCE,
        },
    )


def _run(
    monkeypatch, capsys, root: Path, *argv: str
) -> tuple[int, str, str]:
    return invoke_cli(monkeypatch, capsys, root, argv)


def test_scan_next_fix_resolve_rescan_corroborates_and_drains_queue(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    root = _write_project(tmp_path)

    code, out, err = _run(monkeypatch, capsys, root, "scan")
    assert code == 0, out + err

    code, out, err = _run(monkeypatch, capsys, root, "next", "--format", "json")
    assert code == 0, out + err
    served = json.loads(out)["items"]
    assert served, out
    item_id = served[0]["id"]
    # The built-in smells detector owns this item: no optional tool needed.
    assert item_id == "smells::src/app.py::unreachable_code"

    (root / "src" / "app.py").write_text(_FIXED_SOURCE, encoding="utf-8")

    # No --force-resolve and no --attest: --confirm records the note itself.
    code, out, err = _run(
        monkeypatch,
        capsys,
        root,
        "plan",
        "resolve",
        item_id,
        "--note",
        _NOTE,
        "--confirm",
    )
    assert code == 0, out + err

    code, out, err = _run(monkeypatch, capsys, root, "scan")
    assert code == 0, out + err

    item = state_mod.load_state(state_file(root))["work_items"][item_id]
    assert item["status"] == "fixed"
    assert item["resolution_kind"] == "scan_corroborated"
    assert item["resolution_attestation"]["scan_verified"] is True

    code, out, err = _run(monkeypatch, capsys, root, "next", "--format", "json")
    assert code == 0, out + err
    queued = [entry["id"] for entry in json.loads(out)["items"]]
    assert item_id not in queued
