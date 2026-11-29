"""Tests for the AST-derived structural helpers the architecture tests rely on.

``amussis.tests._import_edges`` is test infrastructure: a bug in it silently
weakens every architecture test that uses it, and a false *negative* is
invisible — the importing test simply stays green. These tests therefore check
both directions: what the helper must report, and what it must not.

The two defects these guard against were both live in this suite:

* a text scan that missed ``from . import plan_api`` while tripping on a
  docstring that mentioned it, and
* ``hasattr(module, "build_x")`` used to prove a module *calls* ``build_x``,
  which stays true when the call is deleted and the import is left behind.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

from amussis.tests._import_edges import (
    absolute_imports,
    called_names,
    imported_modules,
    imports_from_module,
    imports_under,
    offending_files,
)


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """Import a throwaway package rooted at *tmp_path*."""
    package = tmp_path / "sandbox_pkg"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    for name in [n for n in sys.modules if n == "sandbox_pkg" or n.startswith("sandbox_pkg.")]:
        monkeypatch.delitem(sys.modules, name, raising=False)
    return package


def _write(package, relative: str, source: str):
    target = package / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(source, encoding="utf-8")
    return target


def test_imported_modules_reports_absolute_and_relative_imports(sandbox):
    _write(sandbox, "sub/__init__.py", "")
    _write(sandbox, "sub/dep.py", "VALUE = 1\n")
    _write(
        sandbox,
        "sub/mod.py",
        "import os.path\n"
        "from sandbox_pkg.sub import dep\n"
        "from . import dep as relative_dep\n"
        "from .dep import VALUE\n",
    )

    found = imported_modules(importlib.import_module("sandbox_pkg.sub.mod"))

    assert "os.path" in found
    assert "sandbox_pkg.sub" in found and "sandbox_pkg.sub.dep" in found
    # `from . import dep` must resolve to the absolute sibling module.
    assert "sandbox_pkg.sub.dep" in found
    assert "sandbox_pkg.sub.dep.VALUE" in found


def test_imports_under_matches_the_prefix_and_below_only(sandbox):
    _write(sandbox, "alpha/__init__.py", "thing = 1\n")
    _write(sandbox, "alphaX.py", "")
    _write(
        sandbox,
        "mod.py",
        "import sandbox_pkg.alpha\n"
        "from sandbox_pkg.alpha import thing\n"
        "import sandbox_pkg.alphaX\n",
    )
    module = importlib.import_module("sandbox_pkg.mod")

    assert imports_under(module, "sandbox_pkg.alpha") == {
        "sandbox_pkg.alpha",
        "sandbox_pkg.alpha.thing",
    }
    # `sandbox_pkg.alphaX` shares a string prefix but is a different package.
    assert "sandbox_pkg.alphaX" not in imports_under(module, "sandbox_pkg.alpha")


def test_imports_from_module_returns_symbols_from_that_exact_module(sandbox):
    _write(sandbox, "one.py", "A = 1\nB = 2\n")
    _write(sandbox, "two.py", "C = 3\n")
    _write(
        sandbox,
        "user.py",
        "from sandbox_pkg.one import A, B\nfrom sandbox_pkg.two import C\n",
    )
    module = importlib.import_module("sandbox_pkg.user")

    assert imports_from_module(module, "sandbox_pkg.one") == {"A", "B"}
    assert imports_from_module(module, "sandbox_pkg.two") == {"C"}
    assert imports_from_module(module, "sandbox_pkg.missing") == set()


def test_called_names_includes_bare_calls_and_excludes_attribute_calls(sandbox):
    _write(
        sandbox,
        "calls.py",
        "def helper():\n"
        "    return 1\n"
        "\n"
        "class Thing:\n"
        "    def method(self):\n"
        "        return 2\n"
        "\n"
        "def run():\n"
        "    helper()\n"
        "    Thing().method()\n",
    )

    called = called_names(importlib.import_module("sandbox_pkg.calls"))

    assert "helper" in called
    assert "Thing" in called
    # Attribute calls are not bare-name calls; `method` must not be reported.
    assert "method" not in called


def test_called_names_does_not_report_a_merely_imported_builder(sandbox):
    """The dead-import shape: imported but never called.

    This is exactly what `hasattr(module, "build_x")` cannot distinguish, and
    why the composition tests assert on call sites.
    """
    _write(
        sandbox,
        "registry.py",
        "from sandbox_pkg.shared import build_registry\n"
        "\n"
        "def make():\n"
        "    return {}\n",
    )
    _write(sandbox, "shared.py", "def build_registry():\n    return {}\n")
    module = importlib.import_module("sandbox_pkg.registry")

    assert hasattr(module, "build_registry") is True
    assert "build_registry" not in called_names(module)

    # ...and the same module *does* report it once the call exists.
    _write(
        sandbox,
        "registry_called.py",
        "from sandbox_pkg.shared import build_registry\n"
        "\n"
        "def make():\n"
        "    return build_registry()\n",
    )
    called = called_names(importlib.import_module("sandbox_pkg.registry_called"))
    assert "build_registry" in called


def test_absolute_imports_skips_relative_imports_without_a_package(sandbox):
    path = _write(
        sandbox,
        "mixed.py",
        "import os\nfrom sandbox_pkg.other import x\nfrom . import sibling\n",
    )

    without_package = absolute_imports(path)
    assert "os" in without_package
    assert "sandbox_pkg.other" in without_package
    assert not any(name.endswith("sibling") for name in without_package)

    with_package = absolute_imports(path, package="sandbox_pkg")
    assert "sandbox_pkg.sibling" in with_package


@pytest.mark.parametrize(
    "source",
    [
        "from . import plan_api\n",
        "from .plan_api import thing\n",
        "import sandbox_pkg.plan_api\n",
    ],
)
def test_offending_files_catches_every_spelling_of_the_same_import(sandbox, source):
    _write(sandbox, "legacy.py", source)

    hits = offending_files(sandbox, "sandbox_pkg.plan_api", package="sandbox_pkg")

    assert [Path(path).name for path in hits] == ["legacy.py"]


def test_offending_files_catches_a_parent_relative_import(sandbox):
    _write(sandbox, "nested/deep.py", "from .. import plan_api\n")

    hits = offending_files(
        sandbox, "sandbox_pkg.plan_api", package="sandbox_pkg"
    )

    assert [Path(path).name for path in hits] == ["deep.py"]


def test_offending_files_ignores_a_docstring_that_mentions_the_module(sandbox):
    """A text scan fails here; the AST scan must not."""
    _write(
        sandbox,
        "documented.py",
        '"""We no longer use from sandbox_pkg.plan_api import thing."""\n'
        "VALUE = 1\n",
    )

    assert offending_files(sandbox, "sandbox_pkg.plan_api", package="sandbox_pkg") == {}


def test_offending_files_reports_the_offending_names(sandbox):
    _write(sandbox, "clean.py", "import os\n")
    _write(sandbox, "dirty.py", "from sandbox_pkg.plan_api import thing\n")

    hits = offending_files(sandbox, "sandbox_pkg.plan_api", package="sandbox_pkg")

    assert len(hits) == 1
    (path, names), = hits.items()
    assert path.endswith("dirty.py")
    assert names == {"sandbox_pkg.plan_api", "sandbox_pkg.plan_api.thing"}
