"""Contract for the shared generic-plugin declaration skeleton (L7).

``generic_tool_lang`` is the one place the 23 tool-based plugins' wiring lives:
registration through ``generic_lang`` plus name-keyed tree-sitter spec
resolution.  These tests pin the behaviours a regression would silently break —
a plugin losing AST analysis, an opt-out plugin gaining it, the low-level
``generic_lang`` contract changing under the wrapper, and a plugin drifting
back to a hand-rolled skeleton.
"""

from __future__ import annotations

import importlib

import pytest

from amussis.languages._framework import treesitter as treesitter_pkg
from amussis.languages._framework.generic_parts.plugin import generic_tool_lang
from amussis.languages._framework.generic_support import capabilities
from amussis.languages._framework.generic_support import core as core_pkg
from amussis.languages._framework.generic_support.capabilities import (
    empty_dep_graph,
    noop_extract_functions,
)

TOOLS = [
    {
        "label": "xlint",
        "cmd": "xlint .",
        "fmt": "gnu",
        "id": "xlint_issue",
        "tier": 2,
    }
]

GENERIC = [
    "bash", "clojure", "elixir", "erlang", "fsharp", "haskell", "java",
    "javascript", "julia", "kotlin", "lua", "luau", "nim", "ocaml", "perl",
    "php", "powershell", "r", "ruby", "scala", "scss", "swift", "zig",
]


@pytest.fixture
def restore_capability_registries(clean_generic_registry):
    """Restore the module-global tool-label / spec-ownership registries.

    ``generic_lang`` writes ``capabilities._TOOL_LABELS`` and ``_SPEC_OWNERS``
    keyed on the plugin name.  The shared ``clean_generic_registry`` fixture
    restores the language/detector/policy/hook registries but not these two,
    so a test that re-registers a real plugin name would otherwise leak its
    synthetic tool label into every later test in the process.
    """
    labels = dict(capabilities._TOOL_LABELS)
    owners = dict(capabilities._SPEC_OWNERS)
    yield
    capabilities._TOOL_LABELS.clear()
    capabilities._TOOL_LABELS.update(labels)
    capabilities._SPEC_OWNERS.clear()
    capabilities._SPEC_OWNERS.update(owners)


def _capture_low_level(monkeypatch: pytest.MonkeyPatch, specs: object) -> dict:
    """Intercept the wrapper's function-local imports and record the call."""
    seen: dict = {}

    def fake_generic_lang(name, **kwargs):
        seen["name"] = name
        seen.update(kwargs)
        return "CFG"

    monkeypatch.setattr(treesitter_pkg, "TREESITTER_SPECS", specs)
    monkeypatch.setattr(core_pkg, "generic_lang", fake_generic_lang)
    return seen


def test_spec_resolved_from_registry_by_plugin_name(monkeypatch) -> None:
    seen = _capture_low_level(monkeypatch, {"mylang": "SPEC:mylang"})

    result = generic_tool_lang(
        name="mylang", extensions=[".my"], tools=TOOLS, depth="minimal"
    )

    assert result == "CFG"
    assert seen["name"] == "mylang"
    assert seen["treesitter_spec"] == "SPEC:mylang"
    assert seen["extensions"] == [".my"]
    assert seen["tools"] == TOOLS
    assert seen["depth"] == "minimal"


def test_explicit_none_opts_out_without_a_registry_lookup(monkeypatch) -> None:
    class _NoLookup:
        def get(self, *_args, **_kwargs):
            raise AssertionError("the registry must not be consulted")

    seen = _capture_low_level(monkeypatch, _NoLookup())

    generic_tool_lang(
        name="mylang", extensions=[".my"], tools=TOOLS, treesitter_spec=None
    )

    assert seen["treesitter_spec"] is None


def test_explicit_spec_is_forwarded_unchanged(monkeypatch) -> None:
    sentinel = object()
    seen = _capture_low_level(monkeypatch, {"mylang": "WRONG"})

    generic_tool_lang(
        name="mylang",
        extensions=[".my"],
        tools=TOOLS,
        treesitter_spec=sentinel,
    )

    assert seen["treesitter_spec"] is sentinel


def test_name_absent_from_registry_is_forwarded_as_none(monkeypatch) -> None:
    seen = _capture_low_level(monkeypatch, {})

    generic_tool_lang(name="unregistered", extensions=[".u"], tools=TOOLS)

    assert seen["treesitter_spec"] is None


def test_options_bundle_is_rejected(monkeypatch) -> None:
    """``options=`` would make generic_lang ignore every keyword, spec included."""
    seen = _capture_low_level(monkeypatch, {"mylang": "SPEC:mylang"})

    with pytest.raises(TypeError, match="options="):
        generic_tool_lang(
            name="mylang",
            extensions=[".my"],
            tools=TOOLS,
            options=object(),
        )

    assert seen == {}


@pytest.mark.parametrize("name", GENERIC)
def test_each_generic_plugin_uses_the_shared_helper(name: str) -> None:
    """No plugin may drift back to a hand-rolled ``generic_lang`` skeleton."""
    module = importlib.import_module(f"amussis.languages.{name}")
    assert module.generic_tool_lang is generic_tool_lang


@pytest.mark.usefixtures("clean_generic_registry", "restore_capability_registries")
def test_registry_name_gives_ast_extractors_and_none_does_not() -> None:
    """End to end: a registry-backed name wires tree-sitter; ``None`` does not.

    ``is_available`` is patched so the test does not depend on the optional
    extras being installed — the spec is resolved and the extractor factories
    only close over it, so the wiring is observable either way.
    """
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(treesitter_pkg, "is_available", lambda: True)
        auto_cfg = generic_tool_lang(name="lua", extensions=[".lua"], tools=TOOLS)
        assert auto_cfg.extract_functions is not noop_extract_functions
        assert auto_cfg.build_dep_graph is not empty_dep_graph

        explicit_cfg = generic_tool_lang(
            name="lua", extensions=[".lua"], tools=TOOLS, treesitter_spec=None
        )
        assert explicit_cfg.extract_functions is noop_extract_functions
        assert explicit_cfg.build_dep_graph is empty_dep_graph
