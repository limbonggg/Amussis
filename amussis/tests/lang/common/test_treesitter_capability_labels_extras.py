"""Capability labels on a host that has the tree-sitter extras installed.

Split from ``test_treesitter_capability_labels`` so the pack-dependent half is
one install-profile unit: every test here needs a real grammar, so the whole
module skips together on a core install and is covered by a single ``module``
entry in ``dev/expected_skips.toml``. The sibling module holds the assertions
that must run on both profiles.

``publish_spec_phases`` feeds ``phase_registry``, and ``capability_report``
diffs those labels against ``cfg.phases``. If the publisher advertises a phase
the spec cannot run, the report names it as "not available" on a host that has
the extras installed -- the false alarm these tests lock out.
"""

from __future__ import annotations

import pytest

from amussis.languages._framework.generic_support.capabilities import (
    UNUSED_IMPORTS_LABEL,
    capability_report,
    registered_spec_phase_labels,
)
from amussis.languages._framework.registry.discovery import load_all
from amussis.languages._framework.registry.resolution import get_lang
from amussis.languages._framework.treesitter import (
    TREESITTER_SPECS,
    all_treesitter_phases,
    is_available,
)

# Plugin discovery has to run before the parametrizations below are built.
load_all()

pytestmark = pytest.mark.skipif(
    not is_available(), reason="tree-sitter-language-pack not installed"
)

# Specs whose grammar exposes no import query: the shared bundle never
# registers an unused-imports phase for them, so reporting one missing is a
# false alarm on any host.
NO_IMPORT_QUERY_LANGS = ("swift", "nim", "powershell", "clojure", "gdscript")

# ── Published labels vs. what the factories register ─────────

@pytest.mark.parametrize("name", sorted(TREESITTER_SPECS))
def test_published_labels_equal_the_phases_the_bundle_registers(name):
    """The registry must advertise exactly the phases ``all_treesitter_phases`` returns."""
    expected = tuple(phase.label for phase in all_treesitter_phases(name))
    assert registered_spec_phase_labels(name) == expected

# ── Provisioned host: no phase is reported missing that never applies ──

@pytest.mark.parametrize("lang", NO_IMPORT_QUERY_LANGS)
def test_capability_report_never_names_unused_imports_for_specs_without_imports(lang):
    cfg = get_lang(lang)
    registered = {phase.label for phase in cfg.phases}
    assert UNUSED_IMPORTS_LABEL not in registered

    report = capability_report(cfg)
    missing = report[1] if report is not None else []
    assert UNUSED_IMPORTS_LABEL not in missing

def test_provisioned_full_depth_plugin_without_import_query_stays_silent():
    cfg = get_lang("gdscript")
    assert cfg.integration_depth == "full"
    assert capability_report(cfg) is None
