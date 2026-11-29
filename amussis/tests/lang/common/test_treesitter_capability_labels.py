"""Capability labels must equal the phases a plugin actually registers.

The pack-dependent half of this contract lives in
``test_treesitter_capability_labels_extras``; this module holds the assertions
that must run on both install profiles, so a core host still catches a
publisher that advertises a phase the spec cannot run.

``publish_spec_phases`` feeds ``phase_registry``, and ``capability_report``
diffs those labels against ``cfg.phases``. If the publisher advertises a phase
the spec cannot run, the report names it as "not available" on a host that has
the extras installed -- the false alarm these tests lock out.
"""

from __future__ import annotations

import copy

import pytest

from amussis.languages._framework.generic_support import capabilities
from amussis.languages._framework.generic_support.capabilities import (
    AST_SMELLS_LABEL,
    COHESION_LABEL,
    TREESITTER_PHASE_LABELS,
    UNUSED_IMPORTS_LABEL,
    capability_report,
    registered_spec_phase_labels,
    treesitter_phase_labels_for_spec,
)
from amussis.languages._framework.registry.discovery import load_all
from amussis.languages._framework.registry.resolution import get_lang
from amussis.languages._framework.treesitter import (
    TREESITTER_SPECS,
    get_spec,
)

# Plugin discovery has to run before the parametrizations below are built.
load_all()

# Specs whose grammar exposes no import query: the shared bundle never
# registers an unused-imports phase for them, so reporting one missing is a
# false alarm on any host.
NO_IMPORT_QUERY_LANGS = ("swift", "nim", "powershell", "clojure", "gdscript")


def _bare_host_cfg(name: str):
    """Return ``name``'s config as it would be built without the extras.

    The extras decide at plugin-import time whether the shared phases are
    registered at all, so a bare host is modelled by dropping those phases
    while keeping the capability declaration intact. Plugin configs override
    ``__init__``, so copy rather than ``dataclasses.replace``.
    """
    cfg = copy.copy(get_lang(name))
    cfg.phases = [p for p in cfg.phases if p.label not in TREESITTER_PHASE_LABELS]
    return cfg


# ── Published labels vs. what the factories register ─────────


def test_published_labels_match_the_capabilities_contract():
    """The two independent copies of the gating rule must not drift apart."""
    mismatched = {
        name: (
            registered_spec_phase_labels(name),
            treesitter_phase_labels_for_spec(spec),
        )
        for name, spec in TREESITTER_SPECS.items()
        if registered_spec_phase_labels(name) != treesitter_phase_labels_for_spec(spec)
    }
    assert mismatched == {}


@pytest.mark.parametrize("lang", NO_IMPORT_QUERY_LANGS)
def test_published_labels_omit_unused_imports_without_an_import_query(lang):
    spec = get_spec(lang)
    assert spec is not None
    assert not spec.import_query
    assert registered_spec_phase_labels(lang) == (AST_SMELLS_LABEL, COHESION_LABEL)


def test_bare_host_still_names_every_phase_the_spec_cannot_run(monkeypatch):
    monkeypatch.setattr(capabilities, "has_tree_sitter_language_pack", lambda: False)

    report = capability_report(_bare_host_cfg("go"))
    assert report is not None
    _, missing = report
    assert AST_SMELLS_LABEL in missing
    assert COHESION_LABEL in missing
    assert UNUSED_IMPORTS_LABEL in missing
    assert missing[-1].startswith("tree-sitter extras")


def test_bare_host_omits_phases_that_never_apply(monkeypatch):
    """A phase the spec cannot run is not a phase this host lost."""
    monkeypatch.setattr(capabilities, "has_tree_sitter_language_pack", lambda: False)

    report = capability_report(_bare_host_cfg("swift"))
    assert report is not None
    _, missing = report
    assert AST_SMELLS_LABEL in missing
    assert COHESION_LABEL in missing
    assert UNUSED_IMPORTS_LABEL not in missing
    assert missing[-1].startswith("tree-sitter extras")


def test_bare_host_full_depth_plugin_omits_unused_imports(monkeypatch):
    monkeypatch.setattr(capabilities, "has_tree_sitter_language_pack", lambda: False)

    report = capability_report(_bare_host_cfg("gdscript"))
    assert report is not None
    present, missing = report
    assert present == []
    assert AST_SMELLS_LABEL in missing
    assert COHESION_LABEL in missing
    assert UNUSED_IMPORTS_LABEL not in missing
