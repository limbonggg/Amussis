"""Layout/interoperability checks for colocated language tests."""

from __future__ import annotations

import importlib.util
import tomllib
from pathlib import Path
from unittest.mock import patch

import pytest

try:
    import setuptools
except ImportError:
    setuptools = None  # type: ignore[assignment]

from amussis.base.discovery.file_paths import rel
from amussis.base.tooling import compute_tool_hash
from amussis.engine.contracts.zones import FileZoneMap, Zone
from amussis.languages import get_lang
from amussis.languages._framework.structure_validation import validate_lang_structure
from amussis.tests.lang_contracts import full_langs

# Layout assertions are anchored to the repository that contains this file,
# never to the process CWD: ``get_project_root()`` resolves through the
# runtime context and falls back to the caller's working directory, so the
# suite used to fail or, worse, scan the wrong tree when pytest was invoked
# from anywhere but the checkout root.
REPO_ROOT = Path(__file__).resolve().parents[4]


def _load_pyproject() -> dict:
    return tomllib.loads((REPO_ROOT / "pyproject.toml").read_text())


def _lang_test_rel_path(lang: str) -> str:
    return f"amussis/languages/{lang}/tests"


def _colocated_lang_test_dirs() -> list[Path]:
    """Every ``amussis/languages/<lang>/tests`` directory on disk.

    ``full_langs()`` is deliberately narrower than the disk inventory: it lists
    only the full-depth contract population, so filesystem-wide invariants
    (wheel exclusion, at-least-one-test) must enumerate the directories.
    """
    languages_dir = REPO_ROOT / "amussis" / "languages"
    return sorted(path for path in languages_dir.glob("*/tests") if path.is_dir())


def test_full_langs_pins_the_exact_full_depth_registry():
    """A silent demotion must fail here, not quietly thin eleven contracts.

    ``full_langs()`` is the population behind the cross-language contract
    tests.  Demoting one plugin's ``integration_depth`` removes it from every
    one of those loops with no other failing assertion — the exact silent
    shrinkage the accessor's non-empty guard cannot detect.  Pin the reviewed
    set; admitting or demoting a language is a deliberate edit here.
    """
    assert sorted(full_langs()) == [
        "csharp",
        "cxx",
        "dart",
        "gdscript",
        "go",
        "python",
        "rust",
        "typescript",
    ]


def test_pyproject_discovers_lang_test_paths():
    data = _load_pyproject()
    testpaths = data["tool"]["pytest"]["ini_options"]["testpaths"]
    assert "amussis/tests" in testpaths
    for lang in full_langs():
        assert _lang_test_rel_path(lang) in testpaths


def test_pyproject_collects_every_colocated_lang_test_dir():
    """Every colocated ``tests/`` dir must be collected, whatever its depth.

    ``test_pyproject_discovers_lang_test_paths`` only walks ``full_langs()``,
    so a shallow plugin's suite could sit on disk and never run: Ruby's 13
    tests were outside the suite and one of them was already failing.
    """
    testpaths = set(_load_pyproject()["tool"]["pytest"]["ini_options"]["testpaths"])
    languages_dir = REPO_ROOT / "amussis" / "languages"
    colocated = {
        f"amussis/languages/{path.parent.name}/tests"
        for path in languages_dir.glob("*/tests")
        if any(path.glob("test_*.py"))
    }
    assert colocated, "expected at least one colocated language test directory"
    assert sorted(colocated - testpaths) == [], (
        "colocated language test directories are missing from testpaths"
    )


def test_pyproject_excludes_tests_from_packages():
    data = _load_pyproject()
    excludes = data["tool"]["setuptools"]["packages"]["find"].get("exclude", [])
    assert "amussis.tests" in excludes
    assert "amussis.tests.*" in excludes
    assert "amussis.languages.*.tests" in excludes
    assert "amussis.languages.*.tests.*" in excludes
    assert "*.tests" not in excludes
    assert "*.tests.*" not in excludes


def test_each_lang_has_colocated_tests_dir():
    on_disk = {path.parent.name for path in _colocated_lang_test_dirs()}
    assert on_disk, "expected colocated language test directories"
    for lang in sorted(set(full_langs()) | on_disk):
        test_dir = REPO_ROOT / _lang_test_rel_path(lang)
        assert test_dir.is_dir(), f"missing tests dir for {lang}: {test_dir}"
        init_file = test_dir / "__init__.py"
        assert init_file.is_file(), f"missing tests/__init__.py for {lang}"
        test_files = list(test_dir.glob("test_*.py"))
        assert test_files, f"no test_*.py files in tests dir for {lang}: {test_dir}"


def test_colocated_lang_tests_are_classified_as_test_zone():
    for lang in full_langs():
        cfg = get_lang(lang)
        test_dir = REPO_ROOT / _lang_test_rel_path(lang)
        files = sorted(str(p) for p in test_dir.glob("test_*.py"))
        files += [str(test_dir / "__init__.py")]
        files = [f for f in files if Path(f).exists()]
        assert files, f"expected colocated language test files for {lang}"

        zm = FileZoneMap(
            files,
            cfg.zone_rules,
            rel_fn=lambda path: rel(path, project_root=REPO_ROOT),
        )
        assert all(zm.get(f) == Zone.TEST for f in files), (
            f"{lang} tests not in test zone"
        )


@pytest.mark.skipif(setuptools is None, reason="setuptools not installed")
@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_packaging_excludes_lang_plugin_tests():
    """Language plugin tests/ packages must not ship in the wheel.

    Colocated plugin test modules import pytest, a dev-only dependency the
    project declares nowhere, so shipping them forced pytest onto runtime
    installs. pyproject.toml excludes them; validate_lang_structure no longer
    requires tests/ at install time, so nothing depends on their presence.

    Calls find_packages() with the live pyproject.toml include/exclude values —
    the same engine setuptools uses during pip install — so any future include
    change that re-ships them will fail this test.
    """
    data = _load_pyproject()
    find_cfg = data["tool"]["setuptools"]["packages"]["find"]
    includes = find_cfg.get("include", ["*"])
    excludes = find_cfg.get("exclude", [])

    pkgs = set(
        setuptools.find_packages(str(REPO_ROOT), include=includes, exclude=excludes)
    )

    lang_test_pkgs = [
        f"amussis.languages.{test_dir.parent.name}.tests"
        for test_dir in _colocated_lang_test_dirs()
    ]
    assert lang_test_pkgs, "expected colocated language test packages on disk"
    shipped = [pkg for pkg in lang_test_pkgs if pkg in pkgs]
    assert not shipped, (
        f"Language plugin tests/ packages leaked into the wheel despite "
        f"pyproject.toml exclude patterns {excludes!r}: {shipped}."
    )

    leaked = [p for p in sorted(pkgs) if p.startswith("amussis.tests")]
    assert not leaked, f"Top-level test suite leaked into wheel packages: {leaked}"


def test_validate_lang_structure_against_importlib_resolved_path():
    """validate_lang_structure passes at the path Python actually resolves.

    test_each_lang_has_colocated_tests_dir checks the repository root, which always
    passes in source mode even after a bad wheel build. This test uses importlib
    to find where Python has actually resolved each language package — in a wheel
    install that excluded tests/, that's site-packages/amussis/languages/{lang}/
    which lacks tests/ and triggers the ValueError users saw.
    """
    for lang in full_langs():
        lang_pkg = f"amussis.languages.{lang}"
        spec = importlib.util.find_spec(lang_pkg)
        assert spec is not None, f"Cannot find installed package {lang_pkg!r}"
        search_locs = list(spec.submodule_search_locations)
        assert search_locs, f"No search locations for {lang_pkg}"
        lang_dir = Path(search_locs[0])
        validate_lang_structure(lang_dir, lang)


def test_compute_tool_hash_ignores_colocated_tests(tmp_path):
    runtime_file = tmp_path / "core.py"
    runtime_file.write_text("x = 1\n")

    test_dir = tmp_path / "lang/python/tests"
    test_dir.mkdir(parents=True)
    test_file = test_dir / "test_core.py"
    test_file.write_text("def test_x():\n    assert True\n")

    with patch("amussis.base.tooling.TOOL_DIR", tmp_path):
        base = compute_tool_hash()

        test_file.write_text("def test_x():\n    assert 1 == 1\n")
        after_test_edit = compute_tool_hash()
        assert after_test_edit == base

        runtime_file.write_text("x = 2\n")
        after_runtime_edit = compute_tool_hash()
        assert after_runtime_edit != base
