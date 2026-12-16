"""Python AST smell tests through the public ``detect_smells`` seam."""

from __future__ import annotations

from pathlib import Path

from amussis.languages.python.detectors.smells import detect_smells


def test_detect_dead_function_flags_pass_only_function(
    tmp_path: Path, set_project_root: Path
) -> None:
    (tmp_path / "file.py").write_text("def noop():\n    pass\n", encoding="utf-8")

    entries, checked = detect_smells(tmp_path)

    assert checked == 1
    dead_matches = [
        match
        for entry in entries
        if entry["id"] == "dead_function"
        for match in entry["matches"]
    ]
    assert len(dead_matches) == 1
    assert dead_matches[0]["file"] == "file.py"
    assert "noop()" in dead_matches[0]["content"]


def test_detect_monster_function_ignores_small_functions(
    tmp_path: Path, set_project_root: Path
) -> None:
    (tmp_path / "file.py").write_text("def small():\n    return 1\n", encoding="utf-8")

    entries, checked = detect_smells(tmp_path)

    assert checked == 1
    monster_matches = [
        match
        for entry in entries
        if entry["id"] == "monster_function"
        for match in entry["matches"]
    ]
    assert monster_matches == []
