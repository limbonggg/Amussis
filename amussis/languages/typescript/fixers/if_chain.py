"""Empty if-chain fixer: deletes if/else chains where all branches are empty."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from amussis.languages._framework.base.types import FixResult
from amussis.languages.typescript.detectors.smells.helpers import scan_code
from amussis.languages.typescript.fixers.fixer_entry_removal import remove_entry_ranges
from amussis.languages.typescript.fixers.fixer_io import apply_fixer


def fix_empty_if_chain(
    entries: list[dict[str, Any]],
    *,
    dry_run: bool = False,
    path: Path | None = None,
) -> FixResult:
    """Delete if/else chains where all branches are empty."""

    def transform(
        lines: list[str],
        file_entries: list[dict[str, Any]],
    ) -> tuple[list[str], list[str]]:
        new_lines = remove_entry_ranges(lines, file_entries, _find_if_chain_end)
        return new_lines, ["empty_if_chain"]

    return FixResult(entries=apply_fixer(entries, transform, dry_run=dry_run))


def _next_code_line(lines: list[str], start: int) -> int:
    j = start
    while j < len(lines) and lines[j].strip() == "":
        j += 1
    return j


def _else_follows(lines: list[str], i: int, ci: int, line: str) -> bool:
    if line[ci + 1 :].strip().startswith("else"):
        return True
    j = _next_code_line(lines, i + 1)
    return j < len(lines) and lines[j].strip().startswith("else")


class _IfChainBraceTracker:
    """Tracks brace balance and chain-closing state for one if/else chain."""

    def __init__(self, lines: list[str]) -> None:
        self.lines = lines
        self.brace_depth = 0
        self.found_brace = False

    def consume(self, line_index: int, char_index: int, char: str) -> bool:
        if char == "{":
            self.brace_depth += 1
            self.found_brace = True
            return False
        if char == "}":
            self.brace_depth -= 1
            return (
                self.found_brace
                and self.brace_depth == 0
                and not _else_follows(
                    self.lines,
                    line_index,
                    char_index,
                    self.lines[line_index],
                )
            )
        return False


def _find_if_chain_end(lines: list[str], start: int) -> int | None:
    """Find the last line of an if/else chain starting at `start`.

    Tracks brace depth. Chain ends when braces balance and no else follows.
    """
    tracker = _IfChainBraceTracker(lines)

    for i in range(start, min(start + 100, len(lines))):
        line = lines[i]
        for ci, ch, in_s in scan_code(line):
            if in_s:
                continue
            if tracker.consume(i, ci, ch):
                return i

    return None
