"""Measured-file helpers for generic external-tool detectors and fixers."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any

from amussis.base.discovery.file_paths import rel_to_project, resolve_scan_file
from amussis.engine.contracts.zones import EXCLUDED_ZONE_VALUES, classify_file

FileFinder = Callable[[Path], list[str]]


def _zone_value(zone: object) -> str:
    return str(getattr(zone, "value", zone))


def _scored_file_count(files: Sequence[str], path: Path, lang: Any) -> int:
    """Count discovered files that occupy the scored denominator."""
    zone_map = getattr(lang, "zone_map", None)
    if zone_map is not None:
        return sum(
            1
            for filepath in files
            if _zone_value(zone_map.get(filepath)) not in EXCLUDED_ZONE_VALUES
        )
    zone_rules = getattr(lang, "zone_rules", None)
    if zone_rules:
        return sum(
            1
            for filepath in files
            if _zone_value(
                classify_file(
                    rel_to_project(resolve_scan_file(filepath, scan_root=path)),
                    zone_rules,
                )
            )
            not in EXCLUDED_ZONE_VALUES
        )
    return len(files)


def scanned_file_count(
    file_finder: FileFinder | None,
    path: Path,
    lang: Any,
) -> int | None:
    """Measured post-discovery/zone source-file count, or ``None`` if unknown."""
    if not callable(file_finder):
        return None
    files = list(file_finder(path))
    return _scored_file_count(files, path, lang)


def discovered_target_files(file_finder: FileFinder, path: Path) -> list[Path]:
    """Absolute, de-duplicated, deterministically ordered target files."""
    root = Path(path).resolve()
    files = file_finder(path)
    resolved: set[Path] = set()
    for filepath in files:
        candidate = Path(filepath)
        resolved.add(
            candidate.resolve()
            if candidate.is_absolute()
            else (root / candidate).resolve()
        )
    return sorted(resolved, key=str)


def scoped_fix_entries(
    entries: Iterable[dict[str, Any]],
    scan_root: Path,
) -> tuple[list[Path], list[dict[str, Any]], int]:
    """Resolve selected issue files inside *scan_root*; report out-of-scope ones."""
    root = Path(scan_root).resolve()
    targets: set[Path] = set()
    scoped_entries: list[dict[str, Any]] = []
    skipped = 0
    for entry in entries:
        raw = entry.get("file")
        if not isinstance(raw, str) or not raw.strip():
            skipped += 1
            continue
        candidate = Path(raw)
        resolved = (
            candidate.resolve()
            if candidate.is_absolute()
            else (root / candidate).resolve()
        )
        try:
            resolved.relative_to(root)
        except ValueError:
            skipped += 1
            continue
        targets.add(resolved)
        scoped_entries.append(entry)
    return sorted(targets, key=str), scoped_entries, skipped


__all__ = [
    "FileFinder",
    "discovered_target_files",
    "scanned_file_count",
    "scoped_fix_entries",
]
