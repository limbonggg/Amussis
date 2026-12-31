"""Ecosystem-specific framework presence detection (deterministic, evidence-based)."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from amussis.base.discovery.paths import get_project_root
from amussis.languages._framework.base.types import LangRuntimeContract

from .registry import ensure_builtin_specs_loaded, list_framework_specs
from .types import (
    DetectionConfig,
    EcosystemFrameworkDetection,
    FrameworkEvidence,
    FrameworkPackageDetection,
    FrameworkSpec,
)

_CACHE_PREFIX = "frameworks.ecosystem.present"
_NESTED_PACKAGE_DISCOVERY_MAX_DEPTH = 4
_NESTED_PACKAGE_DISCOVERY_MAX_PACKAGES = 128
_NESTED_PACKAGE_EXCLUDED_DIRS = frozenset(
    {
        "node_modules",
        ".git",
        "dist",
        "build",
        "vendor",
        "__pycache__",
        ".venv",
        ".env",
        ".next",
        ".nuxt",
        ".output",
        ".tox",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".svn",
        ".hg",
    }
)


def _framework_runtime_cache(lang: LangRuntimeContract | None) -> dict[str, Any] | None:
    """Return scan-scoped framework cache storage."""
    if lang is None:
        return None
    cache = getattr(lang, "runtime_cache", None)
    return cache if isinstance(cache, dict) else None


def _within_project_root(resolved: Path, project_root: Path) -> bool:
    try:
        resolved.relative_to(project_root)
    except ValueError:
        return False
    return True


def _search_upwards_for_package_json(
    start: Path, project_root: Path, *, limit_to_project_root: bool
) -> Path | None:
    cur = start
    while True:
        candidate = cur / "package.json"
        if candidate.is_file():
            return candidate
        if (limit_to_project_root and cur == project_root) or cur.parent == cur:
            return None
        cur = cur.parent


def _find_nearest_package_json(scan_path: Path, project_root: Path) -> Path | None:
    resolved = scan_path if scan_path.is_absolute() else (project_root / scan_path)
    resolved = resolved.resolve()
    if resolved.is_file():
        resolved = resolved.parent

    limit_to_project_root = _within_project_root(resolved, project_root)
    found = _search_upwards_for_package_json(
        resolved, project_root, limit_to_project_root=limit_to_project_root
    )
    if found is not None:
        return found
    candidate = project_root / "package.json"
    return candidate if candidate.is_file() else None


def _safe_resolved_package_json(candidate: Path, boundary: Path) -> Path | None:
    """Return a real package.json inside *boundary*, rejecting symlink escapes."""
    if candidate.is_symlink() or not candidate.is_file():
        return None
    try:
        resolved = candidate.resolve()
        resolved.relative_to(boundary.resolve())
    except (OSError, ValueError):
        return None
    return resolved


def _nested_package_json_paths(scan_root: Path) -> tuple[Path, ...]:
    """Find bounded nested package manifests under *scan_root*, deterministically."""
    boundary = scan_root.resolve()
    found: list[Path] = []
    visited = 0
    for dirpath, dirnames, filenames in os.walk(boundary, topdown=True):
        current = Path(dirpath)
        try:
            depth = len(current.relative_to(boundary).parts)
        except ValueError:
            dirnames[:] = []
            continue
        if depth > _NESTED_PACKAGE_DISCOVERY_MAX_DEPTH:
            dirnames[:] = []
            continue

        kept_dirs: list[str] = []
        for name in sorted(dirnames):
            if name in _NESTED_PACKAGE_EXCLUDED_DIRS or name.startswith(".venv"):
                continue
            child = current / name
            if child.is_symlink():
                continue
            try:
                child_resolved = child.resolve()
                child_resolved.relative_to(boundary)
            except (OSError, ValueError):
                continue
            kept_dirs.append(name)
        dirnames[:] = kept_dirs

        if current == boundary:
            continue
        if "package.json" not in filenames:
            continue
        manifest = _safe_resolved_package_json(
            current / "package.json", boundary
        )
        if manifest is None:
            continue
        found.append(manifest)
        visited += 1
        if visited >= _NESTED_PACKAGE_DISCOVERY_MAX_PACKAGES:
            break
    return tuple(found)


def _node_package_detection(
    *,
    package_json: Path | None,
    package_root: Path,
    project_root: Path,
    specs: dict[str, FrameworkSpec],
) -> FrameworkPackageDetection:
    payload = _read_package_json(package_json) if package_json else {}
    deps, dev_deps, scripts = _node_dependency_sets(payload)
    present = _collect_present_frameworks(
        specs, package_root, project_root, deps, dev_deps, scripts
    )
    _apply_framework_exclusions(specs, present)
    return FrameworkPackageDetection(
        package_root=package_root,
        package_json_relpath=_package_json_relpath(package_json, project_root),
        present=present,
    )


def _merge_framework_evidence(
    packages: tuple[FrameworkPackageDetection, ...],
) -> dict[str, FrameworkEvidence]:
    if len(packages) == 1:
        return {
            framework_id: dict(evidence)
            for framework_id, evidence in packages[0].present.items()
        }
    merged: dict[str, FrameworkEvidence] = {}
    for package in packages:
        for framework_id, evidence in package.present.items():
            target = merged.setdefault(framework_id, {})
            for key, values in evidence.items():
                if not isinstance(values, list):
                    continue
                target_values = target.setdefault(key, [])
                for value in values:
                    if value not in target_values:
                        target_values.append(value)
    return merged


def _read_package_json(package_json: Path) -> dict[str, Any]:
    try:
        payload = json.loads(package_json.read_text())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _dep_set(payload: dict[str, Any], key: str) -> set[str]:
    deps = payload.get(key)
    if not isinstance(deps, dict):
        return set()
    return {str(k) for k in deps.keys()}


def _script_values(payload: dict[str, Any]) -> list[str]:
    scripts = payload.get("scripts")
    if not isinstance(scripts, dict):
        return []
    return [v for v in scripts.values() if isinstance(v, str)]


def _existing_relpaths(
    package_root: Path,
    project_root: Path,
    candidates: tuple[str, ...],
    *,
    kind: str,
) -> tuple[str, ...]:
    hits: list[str] = []
    for relpath in candidates:
        path = (package_root / relpath).resolve()
        ok = path.is_dir() if kind == "dir" else path.is_file()
        if not ok:
            continue
        try:
            hits.append(path.relative_to(project_root).as_posix())
        except ValueError:
            hits.append(path.as_posix())
    return tuple(hits)


def _sorted_overlap(configured: tuple[str, ...], present: set[str]) -> tuple[str, ...]:
    return tuple(sorted(set(configured).intersection(present)))


def _matching_scripts(scripts: list[str], pattern: str | None) -> list[str]:
    if not scripts or not pattern:
        return []
    compiled = re.compile(pattern)
    return [script for script in scripts if compiled.search(script)]


def _has_install_evidence(
    *,
    dep_hits: tuple[str, ...],
    dev_dep_hits: tuple[str, ...],
    config_hits: tuple[str, ...],
    marker_file_hits: tuple[str, ...],
    script_hits: list[str],
) -> bool:
    return bool(
        dep_hits or dev_dep_hits or config_hits or marker_file_hits or script_hits
    )


def _evidence_present(
    *,
    dep_hits: tuple[str, ...],
    dev_dep_hits: tuple[str, ...],
    config_hits: tuple[str, ...],
    marker_file_hits: tuple[str, ...],
    marker_dir_hits: tuple[str, ...],
    script_hits: list[str],
    marker_dirs_imply_presence: bool,
) -> bool:
    if _has_install_evidence(
        dep_hits=dep_hits,
        dev_dep_hits=dev_dep_hits,
        config_hits=config_hits,
        marker_file_hits=marker_file_hits,
        script_hits=script_hits,
    ):
        return True
    return bool(marker_dirs_imply_presence and marker_dir_hits)


def _node_framework_evidence(
    *,
    cfg: DetectionConfig,
    package_root: Path,
    project_root: Path,
    deps: set[str],
    dev_deps: set[str],
    scripts: list[str],
) -> tuple[bool, FrameworkEvidence]:
    dep_hits = _sorted_overlap(cfg.dependencies, deps)
    dev_dep_hits = _sorted_overlap(cfg.dev_dependencies, dev_deps)
    config_hits = _existing_relpaths(package_root, project_root, cfg.config_files, kind="file")
    marker_file_hits = _existing_relpaths(package_root, project_root, cfg.marker_files, kind="file")
    marker_dir_hits = _existing_relpaths(package_root, project_root, cfg.marker_dirs, kind="dir")
    script_hits = _matching_scripts(scripts, cfg.script_pattern)

    present = _evidence_present(
        dep_hits=dep_hits,
        dev_dep_hits=dev_dep_hits,
        config_hits=config_hits,
        marker_file_hits=marker_file_hits,
        marker_dir_hits=marker_dir_hits,
        script_hits=script_hits,
        marker_dirs_imply_presence=cfg.marker_dirs_imply_presence,
    )

    evidence: FrameworkEvidence = {
        "dep_hits": list(dep_hits),
        "dev_dep_hits": list(dev_dep_hits),
        "config_hits": list(config_hits),
        "marker_file_hits": list(marker_file_hits),
        "marker_dir_hits": list(marker_dir_hits),
        "script_hits": script_hits[:5],
    }
    return present, evidence


def _cached_detection(
    cache: dict[str, Any] | None, cache_key: str
) -> EcosystemFrameworkDetection | None:
    if cache is None:
        return None
    cached = cache.get(cache_key)
    return cached if isinstance(cached, EcosystemFrameworkDetection) else None


def _store_detection(
    cache: dict[str, Any] | None,
    cache_key: str,
    result: EcosystemFrameworkDetection,
) -> EcosystemFrameworkDetection:
    if cache is not None:
        cache[cache_key] = result
    return result


def _empty_ecosystem_detection(
    eco: str, project_root: Path
) -> EcosystemFrameworkDetection:
    return EcosystemFrameworkDetection(
        ecosystem=eco,
        package_root=project_root,
        package_json_relpath=None,
        present={},
        packages=(),
    )


def _node_dependency_sets(
    payload: dict[str, Any],
) -> tuple[set[str], set[str], list[str]]:
    deps = (
        _dep_set(payload, "dependencies")
        | _dep_set(payload, "peerDependencies")
        | _dep_set(payload, "optionalDependencies")
    )
    dev_deps = _dep_set(payload, "devDependencies")
    scripts = _script_values(payload)
    return deps, dev_deps, scripts


def _collect_present_frameworks(
    specs: dict[str, FrameworkSpec],
    package_root: Path,
    project_root: Path,
    deps: set[str],
    dev_deps: set[str],
    scripts: list[str],
) -> dict[str, FrameworkEvidence]:
    present: dict[str, FrameworkEvidence] = {}
    for framework_id, spec in specs.items():
        ok, evidence = _node_framework_evidence(
            cfg=spec.detection,
            package_root=package_root,
            project_root=project_root,
            deps=deps,
            dev_deps=dev_deps,
            scripts=scripts,
        )
        if ok:
            present[framework_id] = evidence
    return present


def _apply_framework_exclusions(
    specs: dict[str, FrameworkSpec],
    present: dict[str, FrameworkEvidence],
) -> None:
    present_ids = set(present.keys())
    for framework_id, spec in specs.items():
        if framework_id not in present_ids:
            continue
        for excluded in spec.excludes:
            present.pop(str(excluded), None)


def _package_json_relpath(
    package_json: Path | None, project_root: Path
) -> str | None:
    if package_json is None:
        return None
    if package_json.is_relative_to(project_root):
        return package_json.relative_to(project_root).as_posix()
    return package_json.as_posix()


def detect_ecosystem_frameworks(
    scan_path: Path,
    lang: LangRuntimeContract | None,
    ecosystem: str,
) -> EcosystemFrameworkDetection:
    """Detect framework presence for an ecosystem and scan path (cached per run)."""
    ensure_builtin_specs_loaded()
    eco = str(ecosystem or "").strip().lower()
    resolved_scan_path = Path(scan_path).resolve()
    cache_key = f"{_CACHE_PREFIX}:{eco}:{resolved_scan_path.as_posix()}"
    cache = _framework_runtime_cache(lang)
    cached = _cached_detection(cache, cache_key)
    if cached is not None:
        return cached

    project_root = get_project_root()
    if eco != "node":
        return _store_detection(
            cache, cache_key, _empty_ecosystem_detection(eco, project_root)
        )

    package_json = _find_nearest_package_json(resolved_scan_path, project_root)
    package_root = (package_json.parent if package_json else project_root).resolve()
    specs = list_framework_specs(ecosystem=eco)
    package_detections = [
        _node_package_detection(
            package_json=package_json,
            package_root=package_root,
            project_root=project_root,
            specs=specs,
        )
    ]

    if _within_project_root(resolved_scan_path, project_root):
        scan_root = resolved_scan_path if resolved_scan_path.is_dir() else resolved_scan_path.parent
        seen_roots = {package_root}
        for nested_json in _nested_package_json_paths(scan_root):
            nested_root = nested_json.parent.resolve()
            if nested_root in seen_roots:
                continue
            seen_roots.add(nested_root)
            package_detections.append(
                _node_package_detection(
                    package_json=nested_json,
                    package_root=nested_root,
                    project_root=project_root,
                    specs=specs,
                )
            )

    packages = tuple(package_detections)
    present = _merge_framework_evidence(packages)
    result = EcosystemFrameworkDetection(
        ecosystem=eco,
        package_root=package_root,
        package_json_relpath=_package_json_relpath(package_json, project_root),
        present=present,
        packages=packages,
    )
    return _store_detection(cache, cache_key, result)


__all__ = ["detect_ecosystem_frameworks"]
