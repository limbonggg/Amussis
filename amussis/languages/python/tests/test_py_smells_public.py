"""Public-seam boundary tests for Python AST smell detection."""

from __future__ import annotations

from pathlib import Path

from amussis.languages.python.detectors.smells import detect_smells


def _monster_matches(entries: list[dict]) -> list[dict]:
    return [
        match
        for entry in entries
        if entry["id"] == "monster_function"
        for match in entry["matches"]
    ]


def _monster_source(body_lines: int) -> str:
    body = "\n".join(f"    x_{i} = {i}" for i in range(body_lines))
    return f"def boundary():\n{body}\n"


def test_monster_function_at_150_lines_is_ok(tmp_path: Path) -> None:
    (tmp_path / "boundary.py").write_text(
        _monster_source(149), encoding="utf-8"
    )

    entries, _ = detect_smells(tmp_path)

    assert _monster_matches(entries) == []


def test_monster_function_at_151_lines_is_flagged(tmp_path: Path) -> None:
    (tmp_path / "boundary.py").write_text(
        _monster_source(150), encoding="utf-8"
    )

    entries, _ = detect_smells(tmp_path)

    matches = _monster_matches(entries)
    assert len(matches) == 1
    assert "boundary() - 151 LOC" in matches[0]["content"]
