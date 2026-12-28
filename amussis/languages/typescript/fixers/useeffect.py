"""Dead useEffect fixer: deletes useEffect calls with empty/comment-only bodies."""

from __future__ import annotations

from functools import partial
from pathlib import Path
from typing import Any

from amussis.languages._framework.base.types import FixResult
from amussis.languages.typescript.fixers.fixer_entry_removal import remove_entry_ranges
from amussis.languages.typescript.fixers.fixer_io import apply_fixer
from amussis.languages.typescript.fixers.syntax_scan import find_balanced_end


def fix_dead_useeffect(
    entries: list[dict[str, Any]],
    *,
    dry_run: bool = False,
    path: Path | None = None,
) -> FixResult:
    """Delete useEffect calls with empty/comment-only bodies."""

    def transform(
        lines: list[str],
        file_entries: list[dict[str, Any]],
    ) -> tuple[list[str], list[str]]:
        new_lines = remove_entry_ranges(
            lines,
            file_entries,
            partial(find_balanced_end, track="all"),
            include_leading_comment=True,
        )
        return new_lines, ["dead_useeffect"]

    return FixResult(entries=apply_fixer(entries, transform, dry_run=dry_run))
