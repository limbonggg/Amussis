"""Packaging metadata invariants for required package data."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.version import InvalidVersion, Version

REPO_ROOT = Path(__file__).resolve().parents[3]
_PILLOW_FLOOR = Version("13")
_FLOOR_OPERATORS = frozenset({">=", ">", "==", "===", "~="})


def _load_pyproject() -> dict:
    return tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def _package_data() -> dict[str, list[str]]:
    data = _load_pyproject()
    package_data = data.get("tool", {}).get("setuptools", {}).get("package-data", {})
    assert isinstance(package_data, dict), "tool.setuptools.package-data must be a table"
    return package_data


def _requires_pillow_13(requirement: str) -> bool:
    parsed = Requirement(requirement)
    if parsed.name.lower() != "pillow":
        return False
    for specifier in parsed.specifier:
        if specifier.operator not in _FLOOR_OPERATORS:
            continue
        version_text = specifier.version
        if specifier.operator == "==" and version_text.endswith(".*"):
            version_text = version_text[:-2]
        try:
            if Version(version_text) >= _PILLOW_FLOOR:
                return True
        except InvalidVersion:
            continue
    return False


def test_visualization_template_is_packaged() -> None:
    package_data = _package_data()
    template_files = package_data.get("amussis.app.output")
    assert isinstance(template_files, list), (
        "amussis.app.output package data must be declared in pyproject.toml"
    )
    assert "_viz_template.html" in template_files


def test_py_typed_marker_is_not_shipped() -> None:
    package_data = _package_data()
    classifiers = _load_pyproject().get("project", {}).get("classifiers", [])
    assert isinstance(classifiers, list)
    assert "Typing :: Typed" not in classifiers, (
        "Typing :: Typed must not be advertised while no py.typed marker ships"
    )
    declared = {
        pattern
        for patterns in package_data.values()
        if isinstance(patterns, list)
        for pattern in patterns
    }
    assert "py.typed" not in declared, (
        "amussis/py.typed must not be declared until the whole package is typed"
    )
    assert not (REPO_ROOT / "amussis" / "py.typed").exists(), (
        "amussis/py.typed must not ship while the mypy gate covers curated modules"
    )


def test_nested_test_packages_are_excluded() -> None:
    data = _load_pyproject()
    excludes = (
        data.get("tool", {})
        .get("setuptools", {})
        .get("packages", {})
        .get("find", {})
        .get("exclude", [])
    )
    assert isinstance(excludes, list)
    for pattern in (
        "amussis.tests",
        "amussis.tests.*",
        "amussis.languages.*.tests",
        "amussis.languages.*.tests.*",
    ):
        assert pattern in excludes, f"{pattern} must be excluded from wheel packages"


def test_pillow_floor_is_enforced_for_scorecard_and_full_extras() -> None:
    data = _load_pyproject()
    extras = data.get("project", {}).get("optional-dependencies", {})
    assert isinstance(extras, dict)
    for extra in ("scorecard", "full"):
        requirements = extras.get(extra)
        assert isinstance(requirements, list)
        assert any(_requires_pillow_13(requirement) for requirement in requirements), (
            f"{extra} extra must require Pillow>=13 to exclude vulnerable releases; "
            f"got {requirements!r}"
        )


@pytest.mark.parametrize(
    "requirement",
    [
        "Pillow>=13",
        "pillow>=13.0",
        "Pillow==13.0",
        "Pillow==13.*",
        "Pillow~=13.0",
        "Pillow >= 13 ; python_version >= '3.11'",
    ],
)
def test_pillow_floor_parser_accepts_equivalent_spellings(requirement: str) -> None:
    assert _requires_pillow_13(requirement)


@pytest.mark.parametrize(
    "requirement",
    [
        "Pillow>=12",
        "Pillow>=12.5",
        "Pillow>=12.999",
        "Pillow>12.999",
        "Pillow!=12.99",
        "Pillow<14",
        "numpy>=13",
    ],
)
def test_pillow_floor_parser_rejects_requirements_below_floor(
    requirement: str,
) -> None:
    assert not _requires_pillow_13(requirement)
