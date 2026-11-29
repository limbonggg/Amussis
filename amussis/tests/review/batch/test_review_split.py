"""Tests verifying the review/ package split — all imports work, no circular deps."""

from __future__ import annotations

import importlib
import sys

import pytest

from amussis.intelligence import review


class TestReviewImports:
    """Verify all public names are importable from amussis.intelligence.review."""

    def test_all_exports_importable(self):
        """Every name in __all__ is importable."""
        for name in review.__all__:
            assert hasattr(review, name), f"Missing export: {name}"

    def test_all_exports_visible_in_dir(self):
        """The lazy facade exposes every public name via dir() (PEP 562).

        Runs in a fresh interpreter: in this process, prior getattr()
        resolution has already cached the lazy names into the module
        __dict__, which would mask a missing/broken __dir__.
        """
        probe = (
            "import amussis.intelligence.review as r\n"
            "missing = [n for n in r.__all__ if n not in set(dir(r))]\n"
            "assert not missing, f'Exports hidden from dir(): {missing}'\n"
        )
        import subprocess

        result = subprocess.run(
            [sys.executable, "-c", probe], capture_output=True, text=True
        )
        assert result.returncode == 0, result.stderr

    def test_lazy_exports_map_covers_all(self):
        """_LAZY_EXPORTS and real attributes partition __all__ exactly."""
        for name in review.__all__:
            if name in review._LAZY_EXPORTS:
                module, attr = review._LAZY_EXPORTS[name]
                assert hasattr(
                    __import__(module, fromlist=[attr]), attr
                ), f"{name} maps to missing {module}.{attr}"
            else:
                assert name in review.__dict__, (
                    f"{name} is neither a real attribute nor a lazy mapping"
                )

    def test_key_public_names(self):
        """Key public names resolve to their defining review submodules."""
        key_names = [
            "ReviewContext",
            "build_review_context",
            "import_review_issues",
            "hash_file",
            "DIMENSIONS",
            "build_investigation_batches",
        ]
        for name in key_names:
            assert hasattr(review, name), f"Missing key public name: {name}"
            obj = getattr(review, name)
            if name.isupper() or name.startswith("DEFAULT_"):
                assert obj, f"Key constant {name} should be non-empty"
            else:
                # A stub would also be callable; the export must be the real
                # object defined inside the review package.
                assert obj.__module__.startswith("amussis.intelligence.review"), (
                    f"{name} exported from {obj.__module__}"
                )


class TestSubmoduleImports:
    """Each submodule can be imported independently."""

    @pytest.mark.parametrize(
        "module",
        [
            "amussis.intelligence.review.dimensions.holistic",
            "amussis.intelligence.review.dimensions.lang",
            "amussis.intelligence.review.context",
            "amussis.intelligence.review.selection",
            "amussis.intelligence.review.prepare",
            "amussis.intelligence.review.importing.per_file",
            "amussis.intelligence.review.importing.holistic",
            "amussis.intelligence.review.importing.payload",
        ],
    )
    def test_submodule_importable(self, module):
        mod = importlib.import_module(module)
        # import_module raises when the import fails, so "is not None" could not
        # fail. A submodule that resolves but exposes nothing is a stub, and that
        # is the regression worth catching.
        public_names = [name for name in vars(mod) if not name.startswith("_")]
        assert public_names, f"{module} imported but defines nothing"

    def test_no_circular_import(self):
        """Fresh import of amussis.intelligence.review succeeds without circular import errors."""
        # Remove cached modules to force fresh import
        to_remove = [k for k in sys.modules if k.startswith("amussis.intelligence.review")]
        removed = {}
        for k in to_remove:
            removed[k] = sys.modules.pop(k)
        try:
            # If we get here, no circular import
            imported = importlib.import_module("amussis.intelligence.review")
            assert hasattr(imported, "__all__")
        finally:
            # Restore removed modules
            sys.modules.update(removed)

    def test_runner_parallel_types_import_is_light(self):
        """Importing runner_parallel.types must not drag in the review stack.

        Fresh-interpreter pin for the eager-facade regression the lazy
        __init__ fixed: the type-only leaf used to pull review.context (and
        ~59 modules) through the package __init__.
        """
        import subprocess

        probe = (
            "import sys\n"
            "import amussis.app.commands.review.runner_parallel.types  # noqa: F401\n"
            # types.py legitimately needs batch.core_models and
            # importing.contracts_types; the heavy review.context stack is
            # what the eager package __init__ used to drag in.
            "assert 'amussis.intelligence.review.context' not in sys.modules, (\n"
            "    'runner_parallel.types pulled in the review.context stack'\n"
            ")\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", probe], capture_output=True, text=True
        )
        assert result.returncode == 0, result.stderr
