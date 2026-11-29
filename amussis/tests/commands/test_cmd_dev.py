"""Tests for amussis.app.commands.dev."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.app.commands.dev as dev_mod
from amussis.base.exception_sets import CommandError

REQUIRED_SCAFFOLD_PATHS = [
    "__init__.py",
    "commands.py",
    "extractors.py",
    "phases.py",
    "move.py",
    "review.py",
    "review_data/dimensions.override.json",
    "test_coverage.py",
    "detectors/__init__.py",
    "detectors/deps.py",
    "fixers/__init__.py",
    "tests/__init__.py",
    "tests/test_init.py",
]


def _args(**overrides):
    payload = {
        "dev_action": "scaffold-lang",
        "name": "ruby",
        "extension": [".rb"],
        "marker": ["Gemfile"],
        "default_src": "lib",
        "force": False,
        "wire_pyproject": False,
    }
    payload.update(overrides)
    return SimpleNamespace(**payload)


def test_scaffold_lang_creates_standard_files(tmp_path, monkeypatch):
    monkeypatch.setattr(dev_mod, "get_project_root", lambda: tmp_path)
    dev_mod.cmd_dev(_args())

    lang_dir = tmp_path / "amussis" / "languages" / "ruby"
    assert lang_dir.is_dir()
    for rel_path in REQUIRED_SCAFFOLD_PATHS:
        assert (lang_dir / rel_path).exists(), f"missing scaffold path: {rel_path}"

    init_text = (lang_dir / "__init__.py").read_text()
    assert "register_full_plugin" in init_text
    assert "holistic_review_dimensions=HOLISTIC_REVIEW_DIMENSIONS" in init_text

    review_text = (lang_dir / "review.py").read_text()
    assert "HOLISTIC_REVIEW_DIMENSIONS" in review_text


def test_scaffold_lang_requires_extension(tmp_path, monkeypatch):
    monkeypatch.setattr(dev_mod, "get_project_root", lambda: tmp_path)
    with pytest.raises(CommandError, match="at least one --extension is required"):
        dev_mod.cmd_dev(_args(extension=[]))


def test_scaffold_lang_rejects_invalid_name(tmp_path, monkeypatch):
    monkeypatch.setattr(dev_mod, "get_project_root", lambda: tmp_path)
    with pytest.raises(CommandError, match="language name must match"):
        dev_mod.cmd_dev(_args(name="123ruby"))


def test_scaffold_lang_force_overwrites(tmp_path, monkeypatch):
    monkeypatch.setattr(dev_mod, "get_project_root", lambda: tmp_path)
    dev_mod.cmd_dev(_args())

    target = tmp_path / "amussis" / "languages" / "ruby" / "commands.py"
    target.write_text("SENTINEL\n")

    with pytest.raises(CommandError, match="Language directory already exists"):
        dev_mod.cmd_dev(_args())
    assert target.read_text() == "SENTINEL\n"

    dev_mod.cmd_dev(_args(force=True))
    assert "placeholder detector command" in target.read_text()


def test_scaffold_lang_wires_pyproject_once(tmp_path, monkeypatch):
    monkeypatch.setattr(dev_mod, "get_project_root", lambda: tmp_path)
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        "[tool.setuptools.packages.find]\n"
        'exclude = ["existing"]\n\n'
        "[tool.pytest.ini_options]\n"
        "testpaths = [\n"
        '  "amussis/tests",\n'
        "]\n"
    )

    dev_mod.cmd_dev(_args(wire_pyproject=True))
    first = pyproject.read_text()
    assert "amussis.languages.ruby.tests*" not in first
    assert "amussis/languages/ruby/tests" in first

    dev_mod.cmd_dev(_args(force=True, wire_pyproject=True))
    second = pyproject.read_text()
    assert second.count("amussis.languages.ruby.tests*") == 0
    assert second.count("amussis/languages/ruby/tests") == 1


def test_scaffold_lang_generated_modules_import(tmp_path, monkeypatch):
    """Every generated module must import from the scaffold's own package.

    The move template imported its helpers from ``_framework.commands.base``
    while they live in ``_framework.commands.scaffold``, so every scaffolded
    plugin raised ImportError on its first ``move`` import. The other scaffold
    tests only match template strings, which is why that stayed green.
    """
    monkeypatch.setattr(dev_mod, "get_project_root", lambda: tmp_path)
    dev_mod.cmd_dev(_args(name="scaffoldprobe", extension=[".zz"], marker=["zzprobe"]))

    package = tmp_path / "amussis" / "languages" / "scaffoldprobe"
    languages_pkg = importlib.import_module("amussis.languages")
    monkeypatch.setattr(
        languages_pkg, "__path__", [*languages_pkg.__path__, str(package.parent)]
    )

    modules = [
        "",
        ".phases",
        ".commands",
        ".extractors",
        ".move",
        ".review",
        ".test_coverage",
        ".detectors.deps",
    ]
    try:
        for suffix in modules:
            module = importlib.import_module(f"amussis.languages.scaffoldprobe{suffix}")
            assert module.__file__, f"{module.__name__} has no source file"
            module_file = Path(module.__file__).resolve()
            # ``module.__name__.endswith(...)`` only re-asserted what importlib
            # had just returned. What matters is that the generated module came
            # from the scaffolded package and is not an empty stub.
            assert package.resolve() in module_file.parents, (
                f"{module.__name__} resolved outside the scaffolded package: {module_file}"
            )
            assert module_file.read_text(encoding="utf-8").strip(), (
                f"{module.__name__} was scaffolded empty"
            )
    finally:
        for name in [
            loaded
            for loaded in sys.modules
            if loaded.startswith("amussis.languages.scaffoldprobe")
        ]:
            del sys.modules[name]
        if hasattr(languages_pkg, "scaffoldprobe"):
            delattr(languages_pkg, "scaffoldprobe")
