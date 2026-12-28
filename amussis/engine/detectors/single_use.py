"""Single-use file detection (file-level importer heuristic for inlining candidates)."""

from __future__ import annotations

import logging
from pathlib import Path

from amussis.base.output.fallbacks import log_best_effort_failure
from amussis.base.discovery.file_paths import (
    count_lines,
    rel_to_project,
    resolve_scan_file,
)

logger = logging.getLogger(__name__)
_LANG_PLUGIN_ENTRYPOINTS = frozenset(
    {
        "commands.py",
        "extractors.py",
        "phases.py",
        "move.py",
        "review.py",
        "test_coverage.py",
    }
)


def _is_lang_plugin_entrypoint(path: Path) -> bool:
    """Whether *path* is a language plugin contract file loaded by convention."""
    if path.name not in _LANG_PLUGIN_ENTRYPOINTS:
        return False
    parts = path.parts
    for idx, segment in enumerate(parts[:-2]):
        if segment not in {"lang", "languages"}:
            continue
        plugin_name = parts[idx + 1]
        return bool(plugin_name and not plugin_name.startswith("_"))
    return False


def _is_test_importer(importer: str) -> bool:
    """Whether an importer path points to test code."""
    p = Path(importer)
    if p.name.startswith("test_"):
        return True
    return any(part in {"tests", "test"} for part in p.parts)


def _single_use_candidate(
    filepath: str,
    entry: dict,
    path: Path,
    barrel_names: set[str],
) -> dict | None:
    try:
        p = resolve_scan_file(filepath, scan_root=path)
        if not p.exists():
            return None
        if p.name in barrel_names:
            return None
        if _is_lang_plugin_entrypoint(p):
            return None
        importer = list(entry["importers"])[0]
        if _is_test_importer(importer):
            return None
        loc = count_lines(p)
        if loc < 20 or loc > 300:
            return None
        sole_importer = rel_to_project(importer)
        return {
            "file": filepath,
            "loc": loc,
            "sole_importer": sole_importer,
            "reason": f"Only imported by {sole_importer} — consider inlining",
            "import_count": entry.get("import_count", 0),
        }
    except (OSError, UnicodeDecodeError) as exc:
        log_best_effort_failure(
            logger,
            f"read single-use detector candidate {filepath}",
            exc,
        )
        return None


def detect_single_use_abstractions(
    path: Path,
    graph: dict,
    barrel_names: set[str],
) -> tuple[list[dict], int]:
    """Find files imported by exactly one file as inlining candidates.

    Returns ``(entries, total_files_checked)`` — every file in the
    dependency graph, whose importer count the detector evaluated.
    """
    entries = []
    for filepath, entry in graph.items():
        if entry["importer_count"] != 1:
            continue
        candidate = _single_use_candidate(filepath, entry, path, barrel_names)
        if candidate is not None:
            entries.append(candidate)
    return sorted(entries, key=lambda e: (-e["loc"], e["file"])), len(graph)


__all__ = ["detect_single_use_abstractions"]
