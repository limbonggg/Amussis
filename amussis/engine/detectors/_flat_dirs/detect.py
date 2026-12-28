"""High-level orchestration for flat-directory detection."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import cast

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


def _settings_from_legacy(legacy_settings: dict[str, object]) -> FlatDirDetectionConfig:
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
        raise TypeError(
            f"detect_flat_dirs got unexpected keyword argument(s): {unknown}"
        )

    return resolve_detection_settings(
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


def _resolve_flat_dir_settings(
    config: FlatDirDetectionConfig | None,
    legacy_settings: dict[str, object],
) -> FlatDirDetectionConfig:
    if config is not None and legacy_settings:
        raise TypeError(
            "detect_flat_dirs accepts either config=FlatDirDetectionConfig(...) "
            "or legacy threshold kwargs, not both."
        )
    if config is None and legacy_settings:
        return _settings_from_legacy(legacy_settings)
    return config or FlatDirDetectionConfig()


def _resolved_thin_names(settings: FlatDirDetectionConfig) -> set[str]:
    thin_names = {name.lower() for name in settings.thin_wrapper_names}
    if not thin_names:
        thin_names = set(THIN_WRAPPER_NAMES)
    return thin_names


def _overload_entry(
    dir_path: str,
    file_count: int,
    direct_child_count: int,
    combined_score: int,
) -> dict[str, str | int]:
    overload_entry: dict[str, str | int] = {}
    overload_entry["directory"] = dir_path
    overload_entry["file_count"] = file_count
    overload_entry["child_dir_count"] = direct_child_count
    overload_entry["combined_score"] = combined_score
    overload_entry["kind"] = "overload"
    return overload_entry


def _directory_entry(
    dir_path: str,
    *,
    file_count: int,
    direct_children: set[str],
    direct_child_count: int,
    combined_score: int,
    settings: FlatDirDetectionConfig,
    dir_counts: Counter[str],
    child_dirs: dict,
    thin_names: set[str],
) -> dict | None:
    if dir_path in dir_counts:
        if is_overloaded(
            file_count=file_count,
            direct_child_count=direct_child_count,
            combined_score=combined_score,
            settings=settings,
        ):
            return _overload_entry(
                dir_path,
                file_count,
                direct_child_count,
                combined_score,
            )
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
            return fragmented
    return thin_wrapper_entry(
        dir_path=dir_path,
        thin_names=thin_names,
        file_count=file_count,
        direct_child_count=direct_child_count,
        combined_score=combined_score,
        settings=settings,
        child_dirs=child_dirs,
    )


def detect_flat_dirs(
    path: Path,
    file_finder,
    config: FlatDirDetectionConfig | None = None,
    **legacy_settings: object,
) -> tuple[list[dict], int]:
    """Find overloaded/fragmented directories using count and fan-out heuristics."""
    settings = _resolve_flat_dir_settings(config, legacy_settings)
    files = file_finder(path)
    scan_root = path.resolve()
    dir_counts, child_dirs = build_dir_stats(scan_root, files)
    tracked_dirs = all_tracked_dirs(dir_counts, child_dirs)

    thin_names = _resolved_thin_names(settings)
    entries: list[dict] = []
    for dir_path in sorted(tracked_dirs):
        file_count = int(dir_counts.get(dir_path, 0))
        direct_children = child_dirs.get(dir_path, set())
        direct_child_count = len(direct_children)
        combined_score = file_count + (settings.child_dir_weight * direct_child_count)
        entry = _directory_entry(
            dir_path,
            file_count=file_count,
            direct_children=direct_children,
            direct_child_count=direct_child_count,
            combined_score=combined_score,
            settings=settings,
            dir_counts=dir_counts,
            child_dirs=child_dirs,
            thin_names=thin_names,
        )
        if entry is not None:
            entries.append(entry)
    return sort_entries(entries), len(tracked_dirs)


__all__ = ["detect_flat_dirs"]
