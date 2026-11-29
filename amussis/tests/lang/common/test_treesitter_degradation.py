"""Degradation tests that must run when the tree-sitter extras are absent.

``test_treesitter.py`` skips its entire module when
``tree_sitter_language_pack`` cannot be imported — which is precisely the host
where graceful degradation has to be proven. Nothing here needs a real parse,
so this module deliberately carries no availability guard: every test runs on a
bare install and on a full one, and tests that do need the extras skip
themselves individually with an accurate reason.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from amussis.languages._framework.generic_support.capabilities import (
    COMPLEXITY_SIGNALS_LABEL,
    EXTRACTION_FALLBACK_LABEL,
    capability_report,
    treesitter_declaration,
    treesitter_phase_contract,
    treesitter_phase_labels,
)
from amussis.languages._framework.registry import state as registry_state
from amussis.languages._framework.registry.discovery import load_all
from amussis.languages._framework.registry.resolution import get_lang
from amussis.languages._framework.treesitter import get_spec, is_available

# Phase labels only the tree-sitter phase factories produce. A plugin that
# registers any of these has them because the extras were importable.
TREESITTER_PHASE_LABELS = frozenset(
    {"AST smells", "Responsibility cohesion", "Unused imports"}
)

requires_extras = pytest.mark.skipif(
    not is_available(), reason="tree-sitter-language-pack not installed"
)
requires_no_extras = pytest.mark.skipif(
    is_available(), reason="tree-sitter-language-pack is installed, nothing degrades"
)

# Plugins declare their tree-sitter surface at import time, so discovery has to
# run before the parametrization below is built.
load_all()

# Languages that declare their surface instead of deriving it from a spec
# registered under their own name: C/C++ borrows two grammars, Rust and
# TypeScript cherry-pick from the shared bundle.
DECLARED_CONTRACT = treesitter_phase_contract()


@pytest.fixture(scope="module")
def langs():
    """Return ``get_lang`` with every plugin module registered."""
    load_all()
    return get_lang


def _registered_treesitter_labels(cfg) -> set[str]:
    return {phase.label for phase in cfg.phases} & TREESITTER_PHASE_LABELS


def _has_treesitter_surface(cfg) -> bool:
    """Return True when ``cfg`` expects phases only the extras can provide."""
    name = getattr(cfg, "name", "")
    if get_spec(name) is not None:
        return True
    declaration = treesitter_declaration(name)
    if declaration is None:
        return False
    return bool(
        declaration.phases
        or declaration.complexity_signals
        or declaration.extraction_fallback
    )


# ── Guards ────────────────────────────────────────────────────


@pytest.mark.usefixtures("clean_generic_registry")
class TestAvailabilityGuards:
    def test_is_available_false_when_uninstalled(self):
        with patch.dict("sys.modules", {"tree_sitter_language_pack": None}):
            # Re-importing won't change the cached _AVAILABLE, so test the guard
            import amussis.languages._framework.treesitter as ts_mod

            saved = ts_mod._AVAILABLE
            ts_mod._AVAILABLE = False
            try:
                assert ts_mod.is_available() is False
            finally:
                ts_mod._AVAILABLE = saved

    def test_generic_lang_stubs_without_treesitter(self):
        """When is_available() is False, generic_lang should use stubs."""
        import amussis.languages._framework.treesitter as ts_mod
        from amussis.languages._framework.generic_support.capabilities import (
            empty_dep_graph,
            noop_extract_functions,
        )

        saved = ts_mod._AVAILABLE
        ts_mod._AVAILABLE = False
        try:
            from amussis.languages._framework.generic_support.core import generic_lang
            from amussis.languages._framework.treesitter.specs.compiled import GO_SPEC

            cfg = generic_lang(
                name="_test_no_ts",
                extensions=[".go"],
                tools=[
                    {
                        "label": "dummy",
                        "cmd": "echo ok",
                        "fmt": "gnu",
                        "id": "dummy_check",
                        "tier": 3,
                    }
                ],
                treesitter_spec=GO_SPEC,
            )
            assert cfg.extract_functions is noop_extract_functions
            assert cfg.build_dep_graph is empty_dep_graph
        finally:
            # The language, its detector and its scoring policy are the fixture's
            # job (clean_generic_registry); _AVAILABLE is module state, not
            # registry state, so the fixture must not know about it.
            ts_mod._AVAILABLE = saved


# ── Capability honesty ────────────────────────────────────────


class TestFullPluginCapabilityHonesty:
    @pytest.mark.parametrize("name", sorted(DECLARED_CONTRACT))
    def test_report_matches_the_phases_actually_registered(self, name, langs):
        """The report must never claim a phase the plugin does not have."""
        cfg = langs(name)
        assert cfg.integration_depth == "full"

        report = capability_report(cfg)
        declared = list(DECLARED_CONTRACT[name])
        registered = _registered_treesitter_labels(cfg)
        lost = [label for label in declared if label not in registered]

        if not lost:
            assert report is None, f"{name}: fully provisioned plugin must stay silent"
            return

        assert report is not None, f"{name}: lost {lost} without reporting them"
        _, missing = report
        assert missing[: len(lost)] == lost

    @requires_no_extras
    @pytest.mark.parametrize("name", sorted(DECLARED_CONTRACT))
    def test_full_plugin_reports_every_phase_it_lost(self, name, langs):
        """A full plugin on a bare install loses every declared tree-sitter phase."""
        cfg = langs(name)
        _, missing = capability_report(cfg)
        for label in DECLARED_CONTRACT[name]:
            assert label in missing

    @requires_no_extras
    def test_missing_phases_name_the_install_hint(self, langs):
        _, missing = capability_report(langs("go"))
        assert missing[-1].startswith("tree-sitter extras")
        assert "amussis[treesitter]" in missing[-1]

    @requires_extras
    @pytest.mark.parametrize("name", sorted(DECLARED_CONTRACT))
    def test_contract_matches_registered_phases(self, name, langs):
        """Drift guard: the contract must equal the phases the plugin adds."""
        cfg = langs(name)
        assert _registered_treesitter_labels(cfg) == set(DECLARED_CONTRACT[name])

    def test_full_plugin_without_optional_phases_stays_silent(self, langs):
        """A full plugin whose phases need no extras is never reported as degraded."""
        cfg = langs("python")
        assert cfg.integration_depth == "full"
        assert capability_report(cfg) is None

    def test_config_without_name_stays_silent(self):
        cfg = SimpleNamespace(integration_depth="full")
        assert capability_report(cfg) is None

    def test_provisioned_full_config_stays_silent(self):
        from amussis.languages._framework.base.types import DetectorPhase

        def _noop(_path, _lang):
            return [], {}

        cfg = SimpleNamespace(
            name="go",
            integration_depth="full",
            phases=[DetectorPhase(label, _noop) for label in treesitter_phase_labels("go")],
        )
        assert capability_report(cfg) is None


class TestEveryLanguageIsCovered:
    """No plugin may lose its tree-sitter surface without saying so.

    These guards are what make the contract data-driven: a plugin is covered by
    registering a spec, or by declaring its surface explicitly. Neither path is a
    hardcoded per-language table that a new plugin can be left out of.
    """

    def test_every_full_plugin_accounts_for_tree_sitter(self):
        """A full plugin either owns a spec or declares what it would lose."""
        unaccounted = [
            name
            for name, cfg in registry_state.all_items()
            if getattr(cfg, "integration_depth", None) == "full"
            and get_spec(name) is None
            and treesitter_declaration(name) is None
        ]
        assert unaccounted == [], (
            "full plugins without a spec must declare their tree-sitter surface "
            f"via declare_treesitter(): {unaccounted}"
        )

    @requires_no_extras
    def test_no_plugin_loses_tree_sitter_support_silently(self):
        """Bare host: every language with a tree-sitter surface must report."""
        silent = [
            name
            for name, cfg in registry_state.all_items()
            if hasattr(cfg, "phases")
            and _has_treesitter_surface(cfg)
            and capability_report(cfg) is None
        ]
        assert silent == [], f"lost tree-sitter phases without reporting: {silent}"

    @requires_no_extras
    def test_generic_plugin_reports_the_signals_it_lost(self, langs):
        """Generic plugins lose tree-sitter complexity signals, not just phases."""
        report = capability_report(langs("javascript"))
        assert report is not None
        _, missing = report
        assert COMPLEXITY_SIGNALS_LABEL in missing

    @requires_no_extras
    def test_rust_reports_its_regex_extraction_fallback(self, langs):
        """The regex fallback keeps the phase running, so it has to be named."""
        report = capability_report(langs("rust"))
        assert report is not None
        _, missing = report
        assert EXTRACTION_FALLBACK_LABEL in missing
        assert missing[-1].startswith("tree-sitter extras")

    @requires_extras
    def test_regex_fallback_is_not_reported_when_provisioned(self, langs):
        """With the extras installed rust extracts properly and says nothing."""
        assert capability_report(langs("rust")) is None

    def test_plugin_without_a_spec_stays_silent(self, langs):
        """A language with no tree-sitter surface has nothing to report."""
        assert get_spec("python") is None
        assert capability_report(langs("python")) is None
