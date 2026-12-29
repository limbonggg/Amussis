"""Cargo manifest and workspace root reads."""

from __future__ import annotations

import copy
import functools
import stat
import threading
import tomllib
from collections import OrderedDict
from pathlib import Path
from typing import Any

from amussis.base.discovery.file_paths import resolve_path
from amussis.base.discovery.paths import get_project_root


def normalize_crate_name(name: str | None) -> str | None:
    """Normalize Cargo package names to Rust crate names."""
    if not name:
        return None
    text = str(name).strip()
    if not text:
        return None
    return text.replace("-", "_")


def read_text_or_none(path: Path | str, *, errors: str = "replace") -> str | None:
    """Read a file as text, returning ``None`` when the file is unavailable."""
    try:
        return Path(resolve_path(str(path))).read_text(errors=errors)
    except OSError:
        return None


def find_manifest_dir(path: Path | str) -> Path | None:
    """Walk up from path to the nearest Cargo.toml root."""
    candidate = Path(resolve_path(str(path)))
    if candidate.is_file():
        candidate = candidate.parent
    for current in (candidate, *candidate.parents):
        if (current / "Cargo.toml").is_file():
            return current
    return None


def read_package_name(manifest_dir: Path) -> str | None:
    """Read package name from Cargo.toml, if present."""
    data = _read_manifest_data(manifest_dir)
    package = data.get("package")
    if not isinstance(package, dict):
        return None
    return normalize_crate_name(package.get("name"))


def read_library_crate_name(manifest_dir: Path) -> str | None:
    """Read the library crate name, falling back to the package name."""
    data = _read_manifest_data(manifest_dir)
    lib = data.get("lib")
    if isinstance(lib, dict):
        name = normalize_crate_name(lib.get("name"))
        if name:
            return name
    package = data.get("package")
    if not isinstance(package, dict):
        return None
    return normalize_crate_name(package.get("name"))


def is_publishable_package(manifest_dir: Path) -> bool:
    """Return whether Cargo permits publishing the package at ``manifest_dir``.

    Public-shape compatibility rules matter for distributable crates, but they
    create noise and harmful churn for explicitly private workspace packages.
    Cargo defaults ``package.publish`` to publishable; workspace inheritance is
    applied only when the member opts in with ``publish.workspace = true``.
    """
    data = _read_manifest_data(manifest_dir)
    package = data.get("package")
    if not isinstance(package, dict):
        return False

    publish = package.get("publish")
    if publish is False:
        return False
    if isinstance(publish, dict) and publish.get("workspace") is True:
        workspace_data = _read_manifest_data(find_workspace_root(manifest_dir))
        workspace = workspace_data.get("workspace")
        workspace_package = (
            workspace.get("package") if isinstance(workspace, dict) else None
        )
        if isinstance(workspace_package, dict):
            return workspace_package.get("publish") is not False
    return True


def _workspace_package(manifest_dir: Path) -> dict[str, Any] | None:
    workspace_data = _read_manifest_data(find_workspace_root(manifest_dir))
    workspace = workspace_data.get("workspace")
    if not isinstance(workspace, dict):
        return None
    package = workspace.get("package")
    return package if isinstance(package, dict) else None


def _version_from_workspace(manifest_dir: Path, version: object) -> bool:
    if not (isinstance(version, dict) and version.get("workspace") is True):
        return False
    workspace_package = _workspace_package(manifest_dir)
    if not isinstance(workspace_package, dict):
        return False
    ws_version = workspace_package.get("version")
    return isinstance(ws_version, str) and bool(ws_version.strip())


def package_has_version(manifest_dir: Path) -> bool:
    """True when the package declares a version (directly or via workspace).

    Used with :func:`is_publishable_package` to gate publishable-API-shape
    advice to versioned packages: an unversioned publishable crate has no
    released surface to harden, so flagging it is churn, not signal.
    """
    data = _read_manifest_data(manifest_dir)
    package = data.get("package")
    if not isinstance(package, dict):
        return False
    version = package.get("version")
    if isinstance(version, str) and version.strip():
        return True
    return _version_from_workspace(manifest_dir, version)


def _read_manifest_data(manifest_dir: Path) -> dict[str, Any]:
    """Parse a Cargo manifest into a dictionary."""
    data = _load_toml_dict(manifest_dir / "Cargo.toml")
    return data or {}


def _manifest_context(
    candidate: Path,
) -> tuple[Path, tuple[tuple[int, int, int] | None, ...]]:
    """Nearest manifest dir plus a stat fingerprint of the ancestor walk.

    One ``stat`` per ancestor ``Cargo.toml`` (``None`` when absent):
    creating, editing, or deleting any of them in normal operation
    changes the fingerprint, so a cached workspace root is
    self-invalidating rather than sticky-stale. The residual case is
    deliberately forged metadata — a rewrite that preserves inode, size,
    and nanosecond mtime (``cp -p``, ``touch -r``, archive restore onto
    the same file) — which no stat-based key can detect; the cache is a
    scan-time performance structure, not a security boundary, and the
    process lifetime bounds the exposure. The ancestor order is fixed by
    the manifest dir already in the cache key, so entries carry only
    ``(st_mtime_ns, st_size, st_ino)``.
    """
    start = candidate.parent if candidate.is_file() else candidate
    manifest_dir: Path | None = None
    fingerprint: list[tuple[int, int, int] | None] = []
    for current in (start, *start.parents):
        try:
            manifest_stat = (current / "Cargo.toml").stat()
        except OSError:
            fingerprint.append(None)
            continue
        fingerprint.append(
            (manifest_stat.st_mtime_ns, manifest_stat.st_size, manifest_stat.st_ino)
        )
        if manifest_dir is None and stat.S_ISREG(manifest_stat.st_mode):
            manifest_dir = current
    return manifest_dir or start, tuple(fingerprint)


def find_workspace_root(path: Path | str | None) -> Path:
    """Return the nearest Cargo workspace root without escaping nested worktrees."""
    if path is None:
        return get_project_root()
    candidate = Path(resolve_path(str(path)))
    manifest_dir, fingerprint = _manifest_context(candidate)
    return _find_workspace_root_cached(
        str(candidate),
        str(manifest_dir),
        fingerprint,
    )


@functools.lru_cache(maxsize=512)
def _find_workspace_root_cached(
    candidate_path: str,
    manifest_dir_path: str,
    fingerprint: tuple[tuple[int, int, int] | None, ...],
) -> Path:
    """Cached ancestor walk for one candidate and manifest fingerprint.

    Resolution asks for the workspace root once per ``use`` specification.
    The cache is process-global like ``test_coverage``'s
    ``_workspace_package_index_for`` (nothing clears that cache in
    production either), but keying on the ancestor-manifest fingerprint
    makes it self-invalidating for normal edits, creations, and deletions
    of any ``Cargo.toml`` on the walk (the forged-metadata residual is
    documented on ``_manifest_context``). ``candidate_path`` participates
    only in the cache key — the walk itself starts from ``manifest_dir``,
    which ``_manifest_context`` already file-adjusted. ``None`` never
    reaches here — it resolves through ``get_project_root()``, which
    memoizes per (env, cwd) input.
    """
    manifest_dir = Path(manifest_dir_path)
    workspace_root = manifest_dir
    for current in (manifest_dir, *manifest_dir.parents):
        manifest = current / "Cargo.toml"
        if not manifest.is_file():
            continue
        data = _load_toml_dict(manifest)
        if data is None:
            continue
        workspace = data.get("workspace")
        if isinstance(workspace, dict):
            return current.resolve()
    return workspace_root.resolve()


_TOML_DICT_CACHE_MAXSIZE = 512
_toml_dict_cache: OrderedDict[tuple[str, int, int, int], dict[str, Any]] = OrderedDict()
_toml_dict_cache_lock = threading.Lock()


def _cached_toml_dict(key: tuple[str, int, int, int]) -> dict[str, Any] | None:
    with _toml_dict_cache_lock:
        cached = _toml_dict_cache.get(key)
        if cached is not None:
            _toml_dict_cache.move_to_end(key)
    return None if cached is None else copy.deepcopy(cached)


def _parse_toml_text(text: str) -> dict[str, Any] | None:
    try:
        data: Any = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    return data


def _store_toml_cache_if_unchanged(
    key: tuple[str, int, int, int],
    data: dict[str, Any],
    manifest_stat: Any,
    resolved: Path,
) -> None:
    try:
        current_stat = resolved.stat()
    except OSError:
        return
    if (current_stat.st_mtime_ns, current_stat.st_size, current_stat.st_ino) != (
        manifest_stat.st_mtime_ns,
        manifest_stat.st_size,
        manifest_stat.st_ino,
    ):
        return
    with _toml_dict_cache_lock:
        _toml_dict_cache[key] = copy.deepcopy(data)
        while len(_toml_dict_cache) > _TOML_DICT_CACHE_MAXSIZE:
            _toml_dict_cache.popitem(last=False)


def _load_toml_dict(path: Path) -> dict[str, Any] | None:
    """Parse a TOML file into a dictionary when possible.

    Memoized by (resolved path, ``st_mtime_ns``, ``st_size``, ``st_ino``) in a bounded
    process-global cache — the same lifecycle as the workspace package
    index, which nothing clears in production — but self-invalidating: a
    manifest edited between calls in one process re-parses instead of
    serving a stale dict. Missing or unparseable files are never cached,
    so creating or fixing the file is seen on the next call. Cache hits
    return a deep copy, so no two callers share (or can mutate) the
    cached object; the stat plus copy still costs far less than a
    re-parse of the same manifest thousands of times per scan.
    """
    resolved = Path(resolve_path(str(path)))
    try:
        manifest_stat = resolved.stat()
    except OSError:
        return None
    key = (
        str(resolved),
        manifest_stat.st_mtime_ns,
        manifest_stat.st_size,
        manifest_stat.st_ino,
    )
    cached = _cached_toml_dict(key)
    if cached is not None:
        return cached
    text = read_text_or_none(resolved)
    if text is None:
        return None
    data = _parse_toml_text(text)
    if data is None:
        return None
    _store_toml_cache_if_unchanged(key, data, manifest_stat, resolved)
    return data


def _clear_toml_dict_cache() -> None:
    with _toml_dict_cache_lock:
        _toml_dict_cache.clear()


setattr(_load_toml_dict, "cache_clear", _clear_toml_dict_cache)


_LIB_TARGET_KINDS = {"lib", "rlib", "dylib", "cdylib", "staticlib", "proc-macro"}


def _nearest_manifest_owner(package_roots: list[Path], target: Path) -> Path | None:
    """Package root nearest to ``target`` (longest containing prefix)."""
    resolved = target.resolve()
    candidates = [root for root in package_roots if resolved.is_relative_to(root)]
    if not candidates:
        return None
    return max(candidates, key=lambda root: len(root.parts))


def _workspace_member(
    package: object, workspace_members: set[object]
) -> dict[str, Any] | None:
    if not isinstance(package, dict) or package.get("id") not in workspace_members:
        return None
    return package


def _member_roots(
    packages: list[Any], workspace_members: set[object]
) -> list[Path]:
    member_roots: list[Path] = []
    for package in packages:
        member = _workspace_member(package, workspace_members)
        if member is None:
            continue
        manifest_path = member.get("manifest_path")
        if isinstance(manifest_path, str) and manifest_path.strip():
            member_roots.append(Path(manifest_path).resolve().parent)
    return member_roots


def _scan_owner_root(
    packages: list[Any],
    workspace_members: set[object],
    scan_path: Path | None,
) -> Path | None:
    if scan_path is None:
        return None
    member_roots = _member_roots(packages, workspace_members)
    if not member_roots:
        return None
    return _nearest_manifest_owner(member_roots, scan_path)


def _package_in_scan(
    package: dict[str, Any], scan_path: Path, owner_root: Path | None
) -> bool:
    manifest_path = package.get("manifest_path")
    if not isinstance(manifest_path, str):
        return False
    package_root = Path(manifest_path).resolve().parent
    scan_root = scan_path.resolve()
    inside_scan = package_root.is_relative_to(scan_root)
    # Ancestry only when this package is the nearest owner of the
    # scan path (scan inside ws/a/src → a, not also ws/root).
    owned_by_me = owner_root is not None and package_root == owner_root
    return inside_scan or owned_by_me


def _target_is_lib(target: object) -> bool:
    if not isinstance(target, dict):
        return False
    kinds = {str(kind) for kind in target.get("kind") or []}
    crate_types = {str(kind) for kind in target.get("crate_types") or []}
    return bool(kinds & _LIB_TARGET_KINDS or crate_types & _LIB_TARGET_KINDS)


def _package_has_lib_target(package: dict[str, Any]) -> bool:
    targets = package.get("targets") or []
    for target in targets:
        if _target_is_lib(target):
            return True
    return False


def _package_lib_name(package: dict[str, Any]) -> str | None:
    name = package.get("name")
    if not isinstance(name, str) or not name.strip():
        return None
    if not _package_has_lib_target(package):
        return None
    return name.strip()


def _selected_workspace_package(
    package: object,
    workspace_members: set[object],
    scan_path: Path | None,
    owner_root: Path | None,
) -> str | None:
    member = _workspace_member(package, workspace_members)
    if member is None:
        return None
    if scan_path is not None and not _package_in_scan(member, scan_path, owner_root):
        return None
    return _package_lib_name(member)


def _extract_workspace_rustdoc_packages(
    payload: dict[str, Any], scan_path: Path | None = None
) -> list[str]:
    workspace_members = set(payload.get("workspace_members") or [])
    packages_payload = payload.get("packages") or []
    # Collect every member root first so ancestry inclusion can apply
    # nearest-manifest ownership (§7.1): scan inside a nested member
    # must not leak its ancestor package.
    owner_root = _scan_owner_root(packages_payload, workspace_members, scan_path)
    packages: list[str] = []
    for package in packages_payload:
        name = _selected_workspace_package(
            package, workspace_members, scan_path, owner_root
        )
        if name is not None:
            packages.append(name)
    return sorted(dict.fromkeys(packages))
