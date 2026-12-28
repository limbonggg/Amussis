"""Shared Dart import-spec candidate resolution."""

from __future__ import annotations

from pathlib import Path


def _package_candidates(
    cleaned: str,
    project_root: Path,
    package_name: str | None,
) -> list[Path]:
    package_ref = cleaned[len("package:") :]
    if "/" not in package_ref:
        return []
    package, rel_path = package_ref.split("/", 1)
    if package_name and package == package_name:
        return [(project_root / "lib" / rel_path).resolve()]
    return []


def import_candidates(
    cleaned: str,
    *,
    source_file: Path,
    project_root: Path,
    package_name: str | None,
) -> list[Path]:
    """Return candidate file paths for one stripped Dart import spec."""
    if cleaned.startswith("package:"):
        return _package_candidates(cleaned, project_root, package_name)
    if cleaned.startswith("./") or cleaned.startswith("../"):
        return [(source_file.parent / cleaned).resolve()]
    if cleaned.startswith("/"):
        return [(project_root / cleaned.lstrip("/")).resolve()]
    # A bare spec is relative to the importing library's URI, so the
    # source directory wins; lib/ stays as the historical fallback.
    return [
        (source_file.parent / cleaned).resolve(),
        (project_root / "lib" / cleaned).resolve(),
    ]


__all__ = ["import_candidates"]
