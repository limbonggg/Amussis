"""The dimension action label must describe what this project can actually run.

Detector metadata is global across languages and a detector registered by
several languages keeps the last registration. ``unused`` is ruff for Python
and the unused-symbol detector for TypeScript, so its fixers are the
TypeScript ones even when the project is Python. The status table used to print
``autofix`` for a Python project whose ``autofix --list`` says
``fixers (python): none yet``, while ``next`` -- which consults the state's
``lang_capabilities`` -- correctly said "manual".
"""

from __future__ import annotations

import pytest

from amussis.base.registry import dimension_action_type
from amussis.languages._framework.registry.discovery import load_all


@pytest.fixture(scope="module", autouse=True)
def _registry_loaded():
    load_all()


def _state(fixers_by_lang: dict[str, list[str]]) -> dict:
    return {
        "lang_capabilities": {
            lang: {"fixers": list(fixers), "typecheck_cmd": ""}
            for lang, fixers in fixers_by_lang.items()
        }
    }


def test_python_without_fixers_is_manual():
    # This is the measured production case: the fixture is Python, its scan
    # stores ``fixers: []``, and the label used to say "autofix".
    state = _state({"python": []})
    assert dimension_action_type("Code quality", state=state) == "manual"
    assert dimension_action_type("Test health", state=state) == "manual"


def test_language_with_a_fixer_keeps_autofix():
    state = _state({"javascript": ["eslint-warning"]})
    assert dimension_action_type("Code quality", state=state) == "autofix"


def test_any_scanned_language_with_a_fixer_is_enough():
    # A merged multi-language state offers autofix when any language can run one.
    state = _state({"python": [], "javascript": ["eslint-warning"]})
    assert dimension_action_type("Code quality", state=state) == "autofix"


def test_unknown_capabilities_keep_the_static_label():
    # No state, no capabilities, or an unreadable entry: nothing to narrow with,
    # so the historical label is preserved rather than guessed to "manual".
    assert dimension_action_type("Code quality") == "autofix"
    assert dimension_action_type("Code quality", state={}) == "autofix"
    assert (
        dimension_action_type("Code quality", state={"lang_capabilities": {"python": {}}})
        == "autofix"
    )
    assert (
        dimension_action_type(
            "Code quality", state={"lang_capabilities": {"python": {"fixers": "nope"}}}
        )
        == "autofix"
    )


def test_manual_dimensions_are_unaffected():
    # A dimension with no auto-fix detector never depended on capabilities.
    assert dimension_action_type("Security", state=_state({"python": []})) == "move"


def test_corrupt_capabilities_do_not_raise():
    state = {"lang_capabilities": {"python": None, "javascript": {"fixers": [1, "x"]}}}
    assert dimension_action_type("Code quality", state=state) in {"autofix", "manual"}
