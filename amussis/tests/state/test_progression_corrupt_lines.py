"""A corrupt progression line is skipped, never a traceback.

``load_progression`` skips malformed lines with a warning, but its catch
missed ``RecursionError``: one hand-corrupted over-nested line killed the
load -- and every command that reads the log -- instead of being skipped
like any other corrupt line.
"""

from __future__ import annotations

from pathlib import Path

from amussis.engine._state.progression_io import load_progression


def test_an_over_nested_progression_line_is_skipped(tmp_path: Path) -> None:
    log = tmp_path / "progression.jsonl"
    nested = "[" * 200_000 + "]" * 200_000
    log.write_text(nested + "\n" + '{"type": "scan_complete"}' + "\n", encoding="utf-8")

    events = load_progression(log)

    assert events == [{"type": "scan_complete"}]
