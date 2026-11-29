"""Regression tests for the language-framework contract residuals.

Covers observed behaviour, plus one AST-level guard for a duplicate
declaration that is runtime-inert (so no behavioural probe can see it):

* **L1** — a generic plugin that borrows another language's tree-sitter spec
  under its own name must still report the phases it loses on a bare host.
  The capability contract is keyed on the spec object, not on ``cfg.name``.
* **L4** — ``integration_depth`` reflects what the plugin declares (a spec, a
  whole-graph dep builder, or hand-written detectors), and first-party
  detector phases are reported as ``custom detectors``, never as ``linting``.
* **L5** — ``TreeSitterLangSpec.implicit_import_uses`` is one field with
  ``(name_pattern, body_pattern)`` semantics.
* **L6** — the callerless helpers stay deleted.
* **PARSE_INIT_ERRORS** — a ``ValueError``/``RuntimeError`` inside extraction
  is not swallowed into "no classes"/regex fallback; a genuine
  ``GrammarUnavailable`` is recorded and logged instead.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from amussis.base.exception_sets import GrammarUnavailable
from amussis.languages._framework.base.types import DetectorPhase
from amussis.languages._framework.generic_support import capabilities as cap
from amussis.languages._framework.generic_support import structural
from amussis.languages._framework.generic_support.core import generic_lang
from amussis.languages._framework.treesitter import RUST_SPEC
from amussis.languages._framework.treesitter import (
    analysis as ts_analysis,
)
from amussis.languages.rust import extractors as rust_extractors


def _raiser(exc: BaseException):
    def _raise(*_args, **_kwargs):
        raise exc

    return _raise


def _tool(label: str) -> list[dict[str, object]]:
    return [
        {
            "label": label,
            "cmd": "echo ok",
            "fmt": "gnu",
            "id": f"{label}_id",
            "tier": 2,
        }
    ]


@pytest.fixture
def clean_contract_registries():
    """Restore the spec-ownership and tool-label registries around a test."""
    owners = dict(getattr(cap, "_SPEC_OWNERS", {}))
    tools = dict(getattr(cap, "_TOOL_LABELS", {}))
    yield
    spec_owners = getattr(cap, "_SPEC_OWNERS", None)
    if spec_owners is not None:
        spec_owners.clear()
        spec_owners.update(owners)
    tool_labels = getattr(cap, "_TOOL_LABELS", None)
    if tool_labels is not None:
        tool_labels.clear()
        tool_labels.update(tools)


# ── L1: the contract is keyed on the spec object ────────────────


@pytest.mark.usefixtures("clean_generic_registry", "clean_contract_registries")
def test_borrowed_spec_plugin_reports_its_phases_on_a_bare_host(monkeypatch):
    """A plugin named ``myrust`` borrowing ``RUST_SPEC`` must not look clean."""
    from amussis.languages._framework import treesitter as ts

    monkeypatch.setattr(ts, "is_available", lambda: False)
    monkeypatch.setattr(cap, "has_tree_sitter_language_pack", lambda: False)

    cfg = generic_lang(
        name="_probe_borrowed",
        extensions=[".rs"],
        tools=_tool("clippy"),
        treesitter_spec=RUST_SPEC,
    )

    expected = cap.treesitter_phase_labels_for_spec(RUST_SPEC)
    assert expected == (
        cap.AST_SMELLS_LABEL,
        cap.COHESION_LABEL,
        cap.UNUSED_IMPORTS_LABEL,
    )
    assert cap._expected_treesitter_capability(cfg).phases == expected

    _, missing = cap.capability_report(cfg)
    assert set(expected) <= set(missing)
    assert cap.COMPLEXITY_SIGNALS_LABEL in missing


@pytest.mark.usefixtures("clean_generic_registry", "clean_contract_registries")
def test_plugin_without_a_spec_has_no_treesitter_surface(monkeypatch):
    from amussis.languages._framework import treesitter as ts

    monkeypatch.setattr(ts, "is_available", lambda: False)
    monkeypatch.setattr(cap, "has_tree_sitter_language_pack", lambda: False)

    cfg = generic_lang(
        name="_probe_nospec",
        extensions=[".zz"],
        tools=_tool("zlint"),
    )

    assert cap._expected_treesitter_capability(cfg).phases == ()
    _, missing = cap.capability_report(cfg)
    assert not (set(cap.TREESITTER_PHASE_LABELS) & set(missing))


@pytest.mark.usefixtures("clean_generic_registry", "clean_contract_registries")
def test_explicit_spec_opt_out_is_not_overridden_by_the_name_lookup(monkeypatch):
    """A plugin that refused a spec keeps refusing it if a spec appears."""
    cfg = generic_lang(
        name="_probe_optout",
        extensions=[".oo"],
        tools=_tool("oolint"),
    )
    assert cap._SPEC_OWNERS["_probe_optout"] == ()
    monkeypatch.setattr(
        cap,
        "registered_spec_phase_labels",
        lambda _name: (cap.AST_SMELLS_LABEL, cap.COHESION_LABEL),
    )
    assert cap._expected_treesitter_capability(cfg).phases == ()


def test_cxx_declares_its_surface_by_spec_identity():
    """C/C++ borrows two grammars; the declaration derives from the specs."""
    from amussis.languages._framework.registry.discovery import load_all
    from amussis.languages._framework.treesitter import C_SPEC, CPP_SPEC

    load_all()
    declaration = cap.treesitter_declaration("cxx")
    assert declaration is not None
    assert declaration.phases == (
        cap.AST_SMELLS_LABEL,
        cap.COHESION_LABEL,
    )
    assert declaration.phases == cap.treesitter_phase_labels_for_spec(
        CPP_SPEC, exclude=(cap.UNUSED_IMPORTS_LABEL,)
    )
    # The borrowed C spec contributes nothing the plugin does not already
    # register; the declaration is the union of both specs' labels.
    assert declaration.phases == cap.treesitter_phase_labels_for_spec(
        C_SPEC, exclude=(cap.UNUSED_IMPORTS_LABEL,)
    )


# ── L4: depth and the tool/custom-detector split ────────────────


@pytest.mark.usefixtures("clean_generic_registry", "clean_contract_registries")
def test_depth_reflects_the_declared_surface():
    dep_only = generic_lang(
        name="_probe_dep",
        extensions=[".dep"],
        tools=_tool("deplint"),
        depth="shallow",
        dep_graph_builder=lambda _path, _files: {},
    )
    custom_only = generic_lang(
        name="_probe_custom",
        extensions=[".cus"],
        tools=_tool("cuslint"),
        depth="shallow",
        custom_phases=[
            DetectorPhase("Probe smells", lambda _path, _lang: ([], {}))
        ],
    )
    plain = generic_lang(
        name="_probe_plain",
        extensions=[".pln"],
        tools=_tool("plnlint"),
        depth="shallow",
    )

    assert dep_only.integration_depth == "standard"
    assert custom_only.integration_depth == "standard"
    assert plain.integration_depth == "shallow"
    _, dep_missing = cap.capability_report(dep_only)
    assert "custom detectors" not in dep_missing


@pytest.mark.usefixtures("clean_generic_registry", "clean_contract_registries")
def test_report_separates_external_tools_from_custom_detectors():
    cfg = generic_lang(
        name="_probe_mixed",
        extensions=[".mix"],
        tools=_tool("mixlint"),
        depth="shallow",
        custom_phases=[
            DetectorPhase("Probe smells", lambda _path, _lang: ([], {}))
        ],
    )
    present, _missing = cap.capability_report(cfg)

    assert "linting (mixlint)" in present
    assert "custom detectors (Probe smells)" in present
    assert not any(
        item.startswith("linting") and "Probe smells" in item for item in present
    )


def test_r_report_names_its_tools_and_its_own_detector_separately():
    from amussis.languages import get_lang
    from amussis.languages._framework.registry.discovery import load_all

    load_all()
    present, _missing = cap.capability_report(get_lang("r"))
    assert "linting (air, jarl, lintr)" in present
    assert "custom detectors (R code smells)" in present


def test_framework_tool_phases_are_reported_as_linting():
    """``Next.js lint`` is an external tool, not a first-party detector."""
    from amussis.app.commands.langs import _get_tool_labels
    from amussis.languages import get_lang
    from amussis.languages._framework.registry.discovery import load_all

    load_all()
    cfg = get_lang("javascript")
    present, _missing = cap.capability_report(cfg)
    assert "linting (ESLint, Next.js lint)" in present
    custom_items = [
        item for item in present if item.startswith("custom detectors")
    ]
    assert any("Next.js framework smells" in item for item in custom_items)
    assert all("Next.js lint" not in item for item in custom_items)
    assert "Next.js lint" in _get_tool_labels(cfg)


# ── L5: one implicit_import_uses field with pattern semantics ────


def test_implicit_import_uses_is_declared_once_with_pattern_semantics():
    import ast
    from pathlib import Path

    from amussis.languages._framework.treesitter import types as ts_types
    from amussis.languages._framework.treesitter.analysis.unused_imports import (
        _is_implicitly_used,
    )
    from amussis.languages._framework.treesitter.types import TreeSitterLangSpec

    source = Path(ts_types.__file__).read_text(encoding="utf-8")
    module = ast.parse(source)
    class_def = next(
        node
        for node in module.body
        if isinstance(node, ast.ClassDef) and node.name == "TreeSitterLangSpec"
    )
    declarations = [
        node
        for node in class_def.body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id == "implicit_import_uses"
    ]
    assert len(declarations) == 1, (
        "implicit_import_uses must be declared exactly once; a second "
        "AnnAssign silently shadows the first"
    )
    assert TreeSitterLangSpec(
        grammar="kotlin", function_query="q", comment_node_types=frozenset()
    ).implicit_import_uses == ()

    spec = TreeSitterLangSpec(
        grammar="kotlin",
        function_query="q",
        comment_node_types=frozenset(),
        implicit_import_uses=((r"^getValue$", r"(?<![\w.])by\s"),),
    )
    assert _is_implicitly_used("getValue", "var x by remember { }", spec) is True
    assert _is_implicitly_used("getValue", "val x = 1", spec) is False


# ── L6: callerless helpers stay deleted ─────────────────────────


def test_callerless_treesitter_helpers_stay_deleted():
    import amussis.languages._framework.base.phase_registry as phase_registry

    for module in (cap, phase_registry):
        assert not hasattr(module, "reset_treesitter_declarations")
        assert not hasattr(module, "registered_spec_names")


# ── PARSE_INIT_ERRORS: no runtime catch-all ─────────────────────


def test_structural_extraction_does_not_swallow_runtime_errors(monkeypatch):
    """A bug inside extraction must not become "no classes"."""
    monkeypatch.setattr(
        ts_analysis.extractors,
        "ts_extract_classes",
        _raiser(RuntimeError("boom")),
    )
    monkeypatch.setattr(
        ts_analysis.extractors,
        "ts_extract_functions",
        lambda *_args, **_kwargs: [],
    )

    with pytest.raises(RuntimeError, match="boom"):
        structural._extract_ts_classes(None, object(), lambda _path: [])


def test_structural_extraction_records_a_missing_grammar(monkeypatch):
    """A genuine init failure degrades loudly, with coverage recorded."""
    lang = SimpleNamespace(detector_coverage={}, coverage_warnings=[])
    monkeypatch.setattr(
        ts_analysis.extractors,
        "ts_extract_classes",
        _raiser(GrammarUnavailable("rust", RuntimeError("no wheel"))),
    )

    assert (
        structural._extract_ts_classes(None, object(), lambda _path: [], lang) == []
    )
    record = lang.detector_coverage["structural"]
    assert record["reason"] == "grammar_unavailable_god_class_extraction"
    assert "god-class" in record["summary"]
    assert lang.coverage_warnings


def test_rust_extraction_does_not_swallow_runtime_errors(monkeypatch):
    monkeypatch.setattr(rust_extractors, "is_available", lambda: True)
    monkeypatch.setattr(
        rust_extractors,
        "ts_extract_functions",
        _raiser(ValueError("bad query")),
    )

    with pytest.raises(ValueError, match="bad query"):
        rust_extractors._extract_with_tree_sitter(None, [])


def test_rust_extraction_warns_and_falls_back_on_a_missing_grammar(
    monkeypatch, caplog
):
    monkeypatch.setattr(rust_extractors, "is_available", lambda: True)
    monkeypatch.setattr(
        rust_extractors,
        "ts_extract_functions",
        _raiser(GrammarUnavailable("rust", RuntimeError("no wheel"))),
    )

    with caplog.at_level(logging.WARNING):
        assert rust_extractors._extract_with_tree_sitter(None, []) is None
    assert any("falling back to regex" in record.message for record in caplog.records)
