"""Debug log fixer: removes tagged console.log lines and cleans up aftermath."""

from __future__ import annotations

import re
import sys
from pathlib import Path

from amussis.base.discovery.file_paths import rel
from amussis.base.output.terminal import colorize
from amussis.languages._framework.base.types import FixResult
from amussis.languages.typescript.fixers.fixer_io import apply_fixer
from amussis.languages.typescript.fixers.logs_cleanup import (
    find_dead_log_variables,
    mark_orphaned_comments,
    remove_empty_blocks,
)
from amussis.languages.typescript.fixers.logs_context import (
    is_logger_wrapper_context,
)
from amussis.languages.typescript.fixers.syntax_scan import (
    collapse_blank_lines,
    find_balanced_end,
)


_ASSIGN_IN_ARGS_RE = re.compile(r"(?<![=!<>])=(?![=>])")


def fix_debug_logs(
    entries: list[dict], *, dry_run: bool = False, path: Path | None = None
) -> FixResult:
    """Remove tagged console.log lines and clean up aftermath (dead vars, empty blocks)."""
    entries_by_file: dict[str, list[dict]] = {}
    for entry in entries:
        entries_by_file.setdefault(entry["file"], []).append(entry)

    def _transform(lines: list[str], file_entries: list[dict]):
        lines_to_remove: set[int] = set()
        for entry in file_entries:
            start = entry["line"] - 1
            if start < 0 or start >= len(lines):
                continue
            if is_logger_wrapper_context(lines, start):
                continue
            # Guard: a log that is the whole body of a braceless
            # control header must not be deleted — the next statement
            # would silently fall under the header.
            prev = next(
                (
                    lines[idx].rstrip()
                    for idx in range(start - 1, -1, -1)
                    if lines[idx].strip()
                ),
                None,
            )
            if prev is not None and (
                (
                    prev.endswith(")")
                    and not prev.endswith((";", "{", "}"))
                )
                or re.fullmatch(r"(?:else|do)\s*", prev)
            ):
                print(
                    colorize(
                        (
                            f"  Warn: skipping {rel(entry['file'])}:{entry['line']} "
                            "— it is the body of a braceless control header"
                        ),
                        "yellow",
                    ),
                    file=sys.stderr,
                )
                continue
            end = find_balanced_end(lines, start, track="parens")
            if end is None:
                print(
                    colorize(
                        (
                            f"  Warn: skipping {rel(entry['file'])}:{entry['line']} "
                            "— could not find statement end"
                        ),
                        "yellow",
                    ),
                    file=sys.stderr,
                )
                continue
            # Guard: nested calls or assignments inside the removed
            # statement carry side effects that must not be deleted.
            region = "".join(lines[start : end + 1])
            if region.count("(") > 1 or _ASSIGN_IN_ARGS_RE.search(region):
                print(
                    colorize(
                        (
                            f"  Warn: skipping {rel(entry['file'])}:{entry['line']} "
                            "— arguments carry side effects"
                        ),
                        "yellow",
                    ),
                    file=sys.stderr,
                )
                continue
            for idx in range(start, end + 1):
                lines_to_remove.add(idx)
            mark_orphaned_comments(lines, start, lines_to_remove)

        lines_to_remove |= find_dead_log_variables(lines, lines_to_remove)
        new_lines = collapse_blank_lines(lines, lines_to_remove)
        new_lines = remove_empty_blocks(new_lines)
        tags = sorted(set(entry.get("tag", "") for entry in file_entries))
        return new_lines, tags

    raw_results = apply_fixer(entries, _transform, dry_run=dry_run)
    return FixResult(
        entries=[
            {
                "file": result["file"],
                "removed": result["removed"],
                "tags": result["removed"],
                "lines_removed": result["lines_removed"],
                "log_count": len(entries_by_file.get(result["file"], [])),
            }
            for result in raw_results
        ]
    )


__all__ = ["fix_debug_logs"]
