"""Python unused detection must distinguish "no linter" from "no findings".

Both fallbacks used to answer a *missing* linter with zero findings:

* ``shutil.which("ruff")`` is ``None`` -> ``python -m ruff`` runs anyway, exits 1
  with "No module named ruff" on stderr and nothing on stdout, which the reader
  took as an empty result;
* ``python -m pyflakes`` on an interpreter without the module exits 1 the same
  way, and the line parser turned that into ``[]``.

``detect_unused`` therefore printed "No unused symbols found." -- exit 0 -- on a
tree no linter had looked at.
"""

from __future__ import annotations

import pytest

from amussis.languages.python.detectors import ruff_cli
from amussis.languages.python.detectors import unused as unused_mod


def _no_module_installed(monkeypatch) -> None:
    """Make `importlib.util.find_spec` report every module as missing."""
    class _Util:
        @staticmethod
        def find_spec(name: str) -> None:
            del name
            return None

    class _Importlib:
        util = _Util()

    monkeypatch.setattr(unused_mod, "importlib", _Importlib())


class TestMissingLinterIsNotACleanResult:
    def test_pyflakes_module_absent_is_unavailable(self, tmp_path, monkeypatch):
        _no_module_installed(monkeypatch)
        monkeypatch.setattr(
            unused_mod,
            "run_bounded",
            lambda *a, **k: pytest.fail("pyflakes must not be invoked when absent"),
        )

        assert unused_mod._try_pyflakes(tmp_path, "all") is None

    def test_ruff_module_absent_is_unavailable(self, tmp_path, monkeypatch):
        monkeypatch.setattr(unused_mod, "resolve_tool_path", lambda tool, root, **k: None)
        _no_module_installed(monkeypatch)
        monkeypatch.setattr(
            ruff_cli,
            "run_bounded",
            lambda *a, **k: pytest.fail("ruff must not be invoked when absent"),
        )

        assert unused_mod._try_ruff(tmp_path, "all") is None

    def test_checked_variant_names_the_missing_linters(self, tmp_path, monkeypatch):
        monkeypatch.setattr(unused_mod, "_try_ruff", lambda path, category: None)
        monkeypatch.setattr(unused_mod, "_try_pyflakes", lambda path, category: None)

        entries, _total, reason = unused_mod.detect_unused_result(tmp_path, "all")

        assert entries == []
        assert reason is not None
        assert "ruff" in reason and "pyflakes" in reason

    def test_a_linter_that_ran_is_never_a_refusal(self, tmp_path, monkeypatch):
        """Zero findings from a linter that really ran is a clean result."""
        monkeypatch.setattr(unused_mod, "_try_ruff", lambda path, category: [])
        monkeypatch.setattr(
            unused_mod,
            "_try_pyflakes",
            lambda path, category: pytest.fail("ruff answered; no fallback needed"),
        )

        entries, _total, reason = unused_mod.detect_unused_result(tmp_path, "all")

        assert entries == []
        assert reason is None

    def test_tolerant_wrapper_still_returns_empty(self, tmp_path, monkeypatch):
        """`scan` must not die because a linter is missing (phases.py contract)."""
        monkeypatch.setattr(unused_mod, "_try_ruff", lambda path, category: None)
        monkeypatch.setattr(unused_mod, "_try_pyflakes", lambda path, category: None)

        entries, total = unused_mod.detect_unused(tmp_path, "all")

        assert entries == []
        assert isinstance(total, int)
