"""High-level orchestration for flat-directory detection."""

from __future__ import annotations

from pathlib import Path
from typing import cast

from amussis.engine.contracts.zones import EXCLUDED_ZONES, FileZoneMap

from .config import (
    DEFAULT_THIN_WRAPPER_NAMES,
    THIN_WRAPPER_NAMES,
    FlatDirDetectionConfig,
    resolve_detection_settings,
)
from .entries import (
    fragmentation_entry,
    is_overloaded,
    sort_entries,
    thin_wrapper_entry,
)
from .stats import all_tracked_dirs, build_dir_stats


_LegacyNumber = int | float | str


def _pop_int(settings: dict[str, object], name: str, default: int) -> int:
    """Pop one legacy integer threshold; ``int`` keeps its exact failure contract."""
    return int(cast(_LegacyNumber, settings.pop(name, default)))


def _pop_float(settings: dict[str, object], name: str, default: float) -> float:
    """Pop one legacy float threshold; ``float`` keeps its exact failure contract."""
    return float(cast(_LegacyNumber, settings.pop(name, default)))


def detect_flat_dirs(
    path: Path,
    file_finder,
    config: FlatDirDetectionConfig | None = None,
    zone_map: FileZoneMap | None = None,
    **legacy_settings: object,
) -> tuple[list[dict], int]:
    """Find overloaded/fragmented directories using count and fan-out heuristics."""
    if config is not None and legacy_settings:
        raise TypeError(
            "detect_flat_dirs accepts either config=FlatDirDetectionConfig(...) "
            "or legacy threshold kwargs, not both."
        )

    if config is None and legacy_settings:
        threshold = _pop_int(legacy_settings, "threshold", 20)
        child_dir_threshold = _pop_int(legacy_settings, "child_dir_threshold", 10)
        child_dir_weight = _pop_int(legacy_settings, "child_dir_weight", 3)
        combined_threshold = _pop_int(legacy_settings, "combined_threshold", 30)
        sparse_parent_child_threshold = _pop_int(
            legacy_settings, "sparse_parent_child_threshold", 8
        )
        sparse_child_file_threshold = _pop_int(
            legacy_settings, "sparse_child_file_threshold", 1
        )
        sparse_child_count_threshold = _pop_int(
            legacy_settings, "sparse_child_count_threshold", 6
        )
        sparse_child_ratio_threshold = _pop_float(
            legacy_settings, "sparse_child_ratio_threshold", 0.7
        )
        thin_wrapper_parent_sibling_threshold = _pop_int(
            legacy_settings, "thin_wrapper_parent_sibling_threshold", 10
        )
        thin_wrapper_max_file_count = _pop_int(
            legacy_settings, "thin_wrapper_max_file_count", 1
        )
        thin_wrapper_max_child_dir_count = _pop_int(
            legacy_settings, "thin_wrapper_max_child_dir_count", 1
        )
        thin_wrapper_names = legacy_settings.pop(
            "thin_wrapper_names",
            DEFAULT_THIN_WRAPPER_NAMES,
        )
        if not isinstance(thin_wrapper_names, tuple):
            thin_wrapper_names = tuple(DEFAULT_THIN_WRAPPER_NAMES)

        if legacy_settings:
            unknown = ", ".join(sorted(legacy_settings.keys()))
            raise TypeError(f"detect_flat_dirs got unexpected keyword argument(s): {unknown}")

        settings = resolve_detection_settings(
            threshold=threshold,
            config=None,
            child_dir_threshold=child_dir_threshold,
            child_dir_weight=child_dir_weight,
            combined_threshold=combined_threshold,
            sparse_parent_child_threshold=sparse_parent_child_threshold,
            sparse_child_file_threshold=sparse_child_file_threshold,
            sparse_child_count_threshold=sparse_child_count_threshold,
            sparse_child_ratio_threshold=sparse_child_ratio_threshold,
            thin_wrapper_parent_sibling_threshold=thin_wrapper_parent_sibling_threshold,
            thin_wrapper_max_file_count=thin_wrapper_max_file_count,
            thin_wrapper_max_child_dir_count=thin_wrapper_max_child_dir_count,
            thin_wrapper_names=thin_wrapper_names,
        )
    else:
        settings = config or FlatDirDetectionConfig()
    files = file_finder(path)
    scan_root = path.resolve()
    scan_counts, scan_child_dirs = build_dir_stats(scan_root, files)
    tracked_dirs = all_tracked_dirs(scan_counts, scan_child_dirs)

    thin_names = {name.lower() for name in settings.thin_wrapper_names}
    if not thin_names:
        thin_names = set(THIN_WRAPPER_NAMES)

    ordered_dirs = sorted(tracked_dirs)
    scored_counts, scored_child_dirs = scan_counts, scan_child_dirs
    scored_dirs = tracked_dirs
    if zone_map is not None:
        scored_files = [
            filepath
            for filepath in files
            if zone_map.get(filepath) not in EXCLUDED_ZONES
        ]
        scored_counts, scored_child_dirs = build_dir_stats(scan_root, scored_files)
        scored_dirs = all_tracked_dirs(scored_counts, scored_child_dirs)
    entries: list[dict] = []
    for dir_path in ordered_dirs:
        if dir_path in scored_dirs:
            dir_counts, child_dirs = scored_counts, scored_child_dirs
        else:
            dir_counts, child_dirs = scan_counts, scan_child_dirs
        file_count = int(dir_counts.get(dir_path, 0))
        direct_children = child_dirs.get(dir_path, set())
        direct_child_count = len(direct_children)
        combined_score = file_count + (settings.child_dir_weight * direct_child_count)
        has_local_files = dir_path in dir_counts

        if has_local_files:
            if is_overloaded(
                file_count=file_count,
                direct_child_count=direct_child_count,
                combined_score=combined_score,
                settings=settings,
            ):
                overload_entry: dict[str, str | int] = {}
                overload_entry["directory"] = dir_path
                overload_entry["file_count"] = file_count
                overload_entry["child_dir_count"] = direct_child_count
                overload_entry["combined_score"] = combined_score
                overload_entry["kind"] = "overload"
                entries.append(overload_entry)
                continue
            fragmented = fragmentation_entry(
                dir_path=dir_path,
                file_count=file_count,
                direct_children=direct_children,
                direct_child_count=direct_child_count,
                combined_score=combined_score,
                settings=settings,
                dir_counts=dir_counts,
                child_dirs=child_dirs,
            )
            if fragmented is not None:
                entries.append(fragmented)
                continue

        thin_wrapper = thin_wrapper_entry(
            dir_path=dir_path,
            thin_names=thin_names,
            file_count=file_count,
            direct_child_count=direct_child_count,
            combined_score=combined_score,
            settings=settings,
            child_dirs=child_dirs,
        )
        if thin_wrapper is not None:
            entries.append(thin_wrapper)
    if zone_map is not None:
        for entry in entries:
            if entry["directory"] not in scored_dirs:
                entry["scoring_excluded"] = True
    return sort_entries(entries), len(scored_dirs)


__all__ = ["detect_flat_dirs"]
