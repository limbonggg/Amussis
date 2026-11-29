"""Direct tests for Python phase module exports/constants."""

from __future__ import annotations

import pytest

import amussis.languages.python.phases as phases
from amussis.languages.framework import get_lang, make_lang_run

PHASE_FUNCS = (
    "phase_unused",
    "phase_structural",
    "phase_responsibility_cohesion",
    "phase_coupling",
    "phase_smells",
    "phase_mutable_state",
    "phase_layer_violation",
    "phase_dict_keys",
)


def test_python_phase_constant_shapes():
    assert isinstance(phases.PY_COMPLEXITY_SIGNALS, list)
    assert isinstance(phases.PY_GOD_RULES, list)
    assert "cli.py" in phases.PY_ENTRY_PATTERNS
    assert "__init__.py" in phases.PY_SKIP_NAMES


@pytest.mark.parametrize("name", PHASE_FUNCS)
def test_each_phase_runs_and_returns_the_phase_contract(name, tmp_path):
    """Every phase must accept ``(path, lang)`` and return ``(issues, potentials)``.

    `assert callable(fn)` could not distinguish a wired phase from a stub that
    raises on call; running it on an empty tree pins the signature and the
    return contract, which is what the scan orchestrator depends on.
    """
    lang = make_lang_run(get_lang("python"))

    issues, potentials = getattr(phases, name)(tmp_path, lang)

    assert issues == []
    assert isinstance(potentials, dict)


def test_phase_unused_reports_a_real_unused_import(tmp_path):
    """The phase must be wired to the real detector, not a no-op."""
    lang = make_lang_run(get_lang("python"))
    (tmp_path / "app.py").write_text(
        "import os\n"
        "\n"
        "def main():\n"
        "    print('x')\n"
        "\n"
        "main()\n",
        encoding="utf-8",
    )

    issues, potentials = phases.phase_unused(tmp_path, lang)

    assert potentials["unused"] == 1
    assert [issue["detector"] for issue in issues] == ["unused"]
    assert "Unused imports: os" in issues[0]["summary"]
    assert issues[0]["detail"]["line"] == 1
