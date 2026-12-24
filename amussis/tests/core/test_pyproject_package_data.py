"""Packaging metadata invariants for required package data."""

from __future__ import annotations

import tomllib
from pathlib import Path


def _package_data() -> dict[str, list[str]]:
    pyproject_path = Path(__file__).resolve().parents[3] / "pyproject.toml"
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    package_data = data.get("tool", {}).get("setuptools", {}).get("package-data", {})
    assert isinstance(package_data, dict), "tool.setuptools.package-data must be a table"
    return package_data


def test_visualization_template_is_packaged() -> None:
    package_data = _package_data()
    template_files = package_data.get("amussis.app.output")
    assert isinstance(template_files, list), (
        "amussis.app.output package data must be declared in pyproject.toml"
    )
    assert "_viz_template.html" in template_files


def test_py_typed_marker_is_packaged() -> None:
    package_data = _package_data()
    marker_files = package_data.get("amussis")
    assert isinstance(marker_files, list), (
        "amussis package data must be declared in pyproject.toml"
    )
    assert "py.typed" in marker_files
    marker = Path(__file__).resolve().parents[3] / "amussis" / "py.typed"
    assert marker.is_file(), "amussis/py.typed must exist on disk"


def test_pillow_floor_is_enforced_for_scorecard_and_full_extras() -> None:
    pyproject_path = Path(__file__).resolve().parents[3] / "pyproject.toml"
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    extras = data.get("project", {}).get("optional-dependencies", {})
    assert isinstance(extras, dict)
    for extra in ("scorecard", "full"):
        requirements = extras.get(extra)
        assert isinstance(requirements, list)
        normalized = {requirement.replace(" ", "") for requirement in requirements}
        assert "Pillow>=13" in normalized, (
            f"{extra} extra must require Pillow>=13 to exclude vulnerable releases; "
            f"got {requirements!r}"
        )
