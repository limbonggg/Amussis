"""Ecosystem-specific framework presence detection (deterministic, evidence-based)."""

from __future__ import annotations

import json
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
    FrameworkSpec,
)

_CACHE_PREFIX = "frameworks.ecosystem.present"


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
    payload = _read_package_json(package_json) if package_json else {}
    deps, dev_deps, scripts = _node_dependency_sets(payload)
    specs = list_framework_specs(ecosystem=eco)
    present = _collect_present_frameworks(
        specs, package_root, project_root, deps, dev_deps, scripts
    )
    _apply_framework_exclusions(specs, present)
    result = EcosystemFrameworkDetection(
        ecosystem=eco,
        package_root=package_root,
        package_json_relpath=_package_json_relpath(package_json, project_root),
        present=present,
    )
    return _store_detection(cache, cache_key, result)


__all__ = ["detect_ecosystem_frameworks"]
