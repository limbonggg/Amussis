"""Cargo manifest and workspace root reads."""

from __future__ import annotations

import tomllib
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


def _read_manifest_data(manifest_dir: Path) -> dict[str, Any]:
    """Parse a Cargo manifest into a dictionary."""
    data = _load_toml_dict(manifest_dir / "Cargo.toml")
    return data or {}


def find_workspace_root(path: Path | str | None) -> Path:
    """Return the nearest Cargo workspace root without escaping nested worktrees."""
    if path is None:
        return get_project_root()

    candidate = Path(resolve_path(str(path))).resolve()
    if candidate.is_file():
        candidate = candidate.parent
    manifest_dir = find_manifest_dir(candidate) or candidate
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


def _load_toml_dict(path: Path) -> dict[str, Any] | None:
    """Parse a TOML file into a dictionary when possible."""
    text = read_text_or_none(path)
    if text is None:
        return None
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return None
    return data if isinstance(data, dict) else None
