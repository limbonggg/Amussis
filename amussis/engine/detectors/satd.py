"""Self-admitted technical debt (SATD) marker detection.

Counts TODO/FIXME/HACK/XXX markers that appear in a comment context.
One entry per file carries the per-marker counts, the total, and the
line of the first marker, so a file with many markers is one finding.

Matching is deliberately text-level and language-agnostic (this module
must not import language knowledge): a marker counts when it appears as
a whole word on a line that contains a comment introducer, or when the
line starts with the marker. Markers are case-sensitive uppercase only,
so prose such as "todos" never matches. A marker word inside a string
literal on an ordinary code line does not count; a marker inside a
string literal that itself contains a comment introducer (for example
``print("# TODO")``) does — that is the accepted cost of not parsing.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from pathlib import Path

from amussis.base.discovery.file_paths import resolve_scan_file
from amussis.base.output.fallbacks import log_best_effort_failure

logger = logging.getLogger(__name__)

DEFAULT_MARKERS: tuple[str, ...] = ("TODO", "FIXME", "HACK", "XXX")

# Substrings that mark a line as carrying a comment in some language.
_COMMENT_INTRODUCERS: tuple[str, ...] = ("#", "//", "/*", "*", "--", "<!--", ";")

# Bounded read: at most this many bytes of a file are scanned and the
# binary probe looks at a leading chunk, so a huge or hostile file costs
# a fixed amount of work.
_MAX_FILE_BYTES = 1_000_000
_BINARY_PROBE_BYTES = 8192


def _marker_patterns(markers: tuple[str, ...]) -> dict[str, re.Pattern[str]]:
    return {marker: re.compile(rf"\b{re.escape(marker)}\b") for marker in markers}


def _line_has_comment_context(line: str) -> bool:
    return any(introducer in line for introducer in _COMMENT_INTRODUCERS)


def _read_marker_text(filepath: str, path: Path) -> str | None:
    try:
        resolved = resolve_scan_file(filepath, scan_root=path)
        with resolved.open("rb") as handle:
            raw = handle.read(_MAX_FILE_BYTES)
    except (OSError, UnicodeDecodeError) as exc:
        log_best_effort_failure(
            logger, f"read SATD detector candidate {filepath}", exc
        )
        return None
    if b"\x00" in raw[:_BINARY_PROBE_BYTES]:
        return None
    return raw.decode("utf-8", errors="replace")


def _line_marker_hits(
    line: str,
    stripped: str,
    patterns: dict[str, re.Pattern[str]],
    markers: tuple[str, ...],
) -> dict[str, int] | None:
    starts_with_marker = any(
        patterns[marker].match(stripped) is not None for marker in markers
    )
    if not starts_with_marker and not _line_has_comment_context(line):
        return None
    hits: dict[str, int] = {}
    for marker in markers:
        count = len(patterns[marker].findall(line))
        if count:
            hits[marker] = count
    return hits or None


def _scan_file_markers(
    filepath: str, path: Path, patterns: dict[str, re.Pattern[str]]
) -> dict | None:
    """Return the per-file SATD entry, or None when the file has no markers."""
    text = _read_marker_text(filepath, path)
    if text is None:
        return None

    counts: dict[str, int] = {}
    first_line: int | None = None
    markers = tuple(patterns)
    for line_number, line in enumerate(text.splitlines(), start=1):
        hits = _line_marker_hits(line, line.lstrip(), patterns, markers)
        if hits is None:
            continue
        for marker, count in hits.items():
            counts[marker] = counts.get(marker, 0) + count
        if first_line is None:
            first_line = line_number
    if not counts:
        return None
    return {
        "file": filepath,
        "markers": counts,
        "count": sum(counts.values()),
        "line": first_line,
    }


def detect_satd(
    path: Path,
    file_finder: Callable[[Path], list[str]],
    *,
    markers: tuple[str, ...] = DEFAULT_MARKERS,
    max_files: int | None = None,
) -> tuple[list[dict], int]:
    """Find files carrying self-admitted technical debt markers.

    Returns ``(entries, examined)`` where each entry is
    ``{"file", "markers", "count", "line"}`` (one per file, sorted by
    file) and ``examined`` is the number of files considered — the
    scoring potential for this detector. Binary files (a null byte in
    the leading chunk) are skipped, at most ``_MAX_FILE_BYTES`` bytes of
    any file are scanned, and ``max_files`` caps how many files are
    examined (in sorted order, so the cap is deterministic).
    """
    files = sorted(file_finder(path))
    if max_files is not None:
        files = files[:max_files]
    patterns = _marker_patterns(markers)
    entries = [
        entry
        for filepath in files
        if (entry := _scan_file_markers(filepath, path, patterns)) is not None
    ]
    entries.sort(key=lambda e: e["file"])
    return entries, len(files)


__all__ = ["DEFAULT_MARKERS", "detect_satd"]
