"""Directory-level structure/coupling context for holistic review."""

from __future__ import annotations

from collections import Counter
from pathlib import PurePosixPath
from typing import Any

from amussis.base.discovery.file_paths import rel_to_project
from amussis.intelligence.review.context import dep_graph_lookup, importer_count


def _ranked_counts(counter: Counter, limit: int) -> dict[str, int]:
    """Emit counter contents as a deterministic ``{name: count}`` mapping.

    ``Counter.most_common`` breaks count ties by insertion order, and the
    insertion order here is driven by dependency-graph *set* iteration, which
    the process hash seed randomizes. Two prepares over identical scan state
    could then emit different orderings -- and different membership at the
    cutoff -- so ties are broken on the directory/edge name itself, making
    the ranking total and insertion-order independent.
    """
    ranked = sorted(counter.items(), key=lambda item: (-item[1], item[0]))
    return dict(ranked[:limit])


def _build_file_info(
    file_contents: dict[str, str], graph: dict
) -> dict[str, dict]:
    file_info: dict[str, dict] = {}
    for filepath, content in file_contents.items():
        rel_path = rel_to_project(filepath)
        loc = len(content.splitlines())
        entry = dep_graph_lookup(graph, filepath)
        fan_in = importer_count(entry)
        imports_raw = entry.get("imports", set())
        fan_out = (
            len(imports_raw)
            if isinstance(imports_raw, set)
            else entry.get("import_count", 0)
        )
        file_info[rel_path] = {"loc": loc, "fan_in": fan_in, "fan_out": fan_out}
    return file_info


def _dir_key(rel_path: str) -> str:
    parts = PurePosixPath(rel_path).parts
    return "." if len(parts) == 1 else "/".join(parts[:-1]) + "/"


def _group_by_directory(file_info: dict[str, dict]) -> dict[str, list[str]]:
    dir_files: dict[str, list[str]] = {}
    for rel_path in file_info:
        dir_files.setdefault(_dir_key(rel_path), []).append(rel_path)
    return dir_files


def _external_dir_counts(
    graph: dict, files_in_dir: list[str], dir_key: str, edge_key: str
) -> Counter:
    counts: Counter = Counter()
    for file in files_in_dir:
        entry = dep_graph_lookup(graph, file)
        for imp in entry.get(edge_key, set()):
            imp_dir = _dir_key(rel_to_project(imp))
            if imp_dir != dir_key:
                counts[imp_dir] += 1
    return counts


def _zone_counts(lang: Any, files_in_dir: list[str]) -> Counter:
    zone_counts: Counter = Counter()
    if lang.zone_map is not None:
        for file in files_in_dir:
            zone_counts[lang.zone_map.get(file).value] += 1
    return zone_counts


def _directory_profile(
    graph: dict,
    lang: Any,
    dir_key: str,
    files_in_dir: list[str],
    file_info: dict[str, dict],
) -> dict | None:
    if len(files_in_dir) < 2:
        return None
    count = len(files_in_dir)
    total_loc = sum(file_info[file]["loc"] for file in files_in_dir)
    avg_fan_in = sum(file_info[file]["fan_in"] for file in files_in_dir) / count
    avg_fan_out = sum(file_info[file]["fan_out"] for file in files_in_dir) / count
    imports_from = _external_dir_counts(graph, files_in_dir, dir_key, "imports")
    imported_by = _external_dir_counts(graph, files_in_dir, dir_key, "importers")
    profile: dict[str, object] = {
        "file_count": count,
        "files": [PurePosixPath(file).name for file in sorted(files_in_dir)],
        "total_loc": total_loc,
        "avg_fan_in": round(avg_fan_in, 1),
        "avg_fan_out": round(avg_fan_out, 1),
    }
    zone_counts = _zone_counts(lang, files_in_dir)
    if zone_counts:
        profile["zones"] = dict(zone_counts)
    if imports_from:
        profile["imports_from_dirs"] = _ranked_counts(imports_from, 10)
    if imported_by:
        profile["imported_by_dirs"] = _ranked_counts(imported_by, 10)
    return profile


def _directory_profiles(
    graph: dict, lang: Any, file_info: dict[str, dict]
) -> tuple[dict[str, dict], dict[str, list[str]]]:
    dir_files = _group_by_directory(file_info)
    profiles: dict[str, dict] = {}
    for dir_key, files_in_dir in dir_files.items():
        profile = _directory_profile(graph, lang, dir_key, files_in_dir, file_info)
        if profile is not None:
            profiles[dir_key] = profile
    return profiles, dir_files


def _root_files(
    rel_paths: list[str], file_info: dict[str, dict]
) -> list[dict]:
    root_files = []
    for rel_path in rel_paths:
        info = file_info[rel_path]
        role = "core" if info["fan_in"] >= 5 else "peripheral"
        root_files.append(
            {
                "file": rel_path,
                "loc": info["loc"],
                "fan_in": info["fan_in"],
                "fan_out": info["fan_out"],
                "role": role,
            }
        )
    if root_files:
        root_files.sort(key=lambda item: -item["fan_in"])
    return root_files


def _coupling_matrix(dir_profiles: dict[str, dict]) -> dict[str, int]:
    edge_counts: Counter = Counter()
    for dir_key, profile in dir_profiles.items():
        for target, count in profile.get("imports_from_dirs", {}).items():
            edge_counts[f"{dir_key} → {target}"] += count
    return _ranked_counts(edge_counts, 20) if edge_counts else {}


def compute_structure_context(
    file_contents: dict[str, str], lang: Any
) -> dict[str, object]:
    """Compute directory profiles, root-level file analysis, and coupling matrix."""
    graph = lang.dep_graph or {}
    structure: dict[str, object] = {}
    file_info = _build_file_info(file_contents, graph)
    dir_profiles, dir_files = _directory_profiles(graph, lang, file_info)
    structure["directory_profiles"] = dir_profiles

    root_files = _root_files(dir_files.get(".", []), file_info)
    if root_files:
        structure["root_files"] = root_files

    coupling_matrix = _coupling_matrix(dir_profiles)
    if coupling_matrix:
        structure["coupling_matrix"] = coupling_matrix

    return structure


__all__ = ["compute_structure_context"]
