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
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from amussis.languages._framework.generic_support import capabilities
from amussis.languages._framework.generic_support import treesitter_probe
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

load_all()

NO_IMPORT_QUERY_LANGS = ("swift", "nim", "powershell", "clojure", "gdscript", "csharp")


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


def test_not_yet_imported_state_is_probed_not_reported_absent(monkeypatch):
    """A report before any tree-sitter import answers from a real attempt.

    The probe records the state; the fake importer proves the import ran.
    ``has_tree_sitter_language_pack`` then agrees with the recorded answer
    instead of defaulting unknown to absent (False).
    """
    from amussis.languages._framework.base import phase_registry

    probed = {"n": 0}

    def fake_probe() -> None:
        probed["n"] += 1
        phase_registry.set_treesitter_extras_state(True, None)

    monkeypatch.setattr(phase_registry, "set_treesitter_probe", lambda _p: None)
    monkeypatch.setattr(phase_registry, "_TREESITTER_EXTRAS", None)
    monkeypatch.setattr(phase_registry, "_PROBE_TREESITTER", fake_probe)
    monkeypatch.setattr(treesitter_probe, "_PROBE_ATTEMPTS", 0)

    assert capabilities.has_tree_sitter_language_pack() is True
    assert probed["n"] == 1
    # Second read hits the recorded state; no re-probe.
    assert capabilities.has_tree_sitter_language_pack() is True
    assert probed["n"] == 1


def test_genuinely_absent_state_reports_absent_without_coverage_synthesis(monkeypatch):
    """Recorded absence stays absent; unknown synthesizes nothing."""
    from amussis.languages._framework.base import phase_registry

    monkeypatch.setattr(phase_registry, "_TREESITTER_EXTRAS", (False, None))
    monkeypatch.setattr(phase_registry, "_PROBE_TREESITTER", None)
    monkeypatch.setattr(treesitter_probe, "_PROBE_ATTEMPTS", 1)

    assert capabilities.has_tree_sitter_language_pack() is False
    assert capabilities._treesitter_unknown() is False
    assert capabilities.treesitter_extras_coverage_records(_bare_host_cfg("go"))


def test_unknown_state_synthesizes_no_reduced_coverage(monkeypatch):
    """No recorded answer (never probed) must not invent absent-extras losses."""
    from amussis.languages._framework.base import phase_registry

    monkeypatch.setattr(phase_registry, "_TREESITTER_EXTRAS", None)
    monkeypatch.setattr(phase_registry, "_PROBE_TREESITTER", None)
    monkeypatch.setattr(treesitter_probe, "_PROBE_ATTEMPTS", 1)

    assert capabilities._treesitter_unknown() is True
    assert capabilities.treesitter_extras_coverage_records(_bare_host_cfg("go")) == []


def test_fresh_interpreter_probes_before_reporting_absent():
    """No treesitter import yet: the predicate probes, never defaults False.

    The in-process pins monkeypatch the probe; this subprocess pin exercises
    the real one-time package import (`_probe_treesitter_extras` fallback)
    in a clean interpreter where nothing imported treesitter first.
    """
    probe = (
        "import json\n"
        "from amussis.languages._framework.generic_support import capabilities as c\n"
        "print(json.dumps({'pack': c.has_tree_sitter_language_pack(),"
        " 'unknown': c._treesitter_unknown()}))\n"
    )
    repo_root = str(Path(__file__).resolve().parents[4])
    proc = subprocess.run(
        [sys.executable, "-c", probe],
        cwd=repo_root,
        capture_output=True,
        text=True,
        timeout=300,
        env={
            **os.environ,
            "PYTHONPATH": os.pathsep.join(
                p for p in (repo_root, os.environ.get("PYTHONPATH")) if p
            ),
        },
    )
    assert proc.returncode == 0, proc.stderr[-2000:]
    lines = [row for row in proc.stdout.splitlines() if row.strip().startswith("{")]
    assert lines, proc.stdout[-2000:]
    data = json.loads(lines[-1])
    # On any host the probed answer is recorded: never (False + unknown).
    assert not (data["pack"] is False and data["unknown"] is True), data


def test_bare_host_full_depth_plugin_omits_unused_imports(monkeypatch):
    monkeypatch.setattr(capabilities, "has_tree_sitter_language_pack", lambda: False)

    report = capability_report(_bare_host_cfg("gdscript"))
    assert report is not None
    present, missing = report
    assert present == []
    assert AST_SMELLS_LABEL in missing
    assert COHESION_LABEL in missing
    assert UNUSED_IMPORTS_LABEL not in missing


def test_registry_clear_rearms_the_one_shot_probe(monkeypatch):
    """A registry clear re-arms the fallback import probe so a later-importable host is probed again."""
    from amussis.languages._framework.base import phase_registry
    from amussis.languages._framework.registry import state as registry_state

    monkeypatch.setattr(phase_registry, "_TREESITTER_EXTRAS", None)
    monkeypatch.setattr(phase_registry, "_PROBE_TREESITTER", None)
    monkeypatch.setattr(treesitter_probe, "_PROBE_ATTEMPTS", 1)

    registry_state.clear()

    # The clear listener re-armed the attempt; the next probe runs the
    # fallback import path again instead of staying unknown forever.
    assert treesitter_probe._PROBE_ATTEMPTS == 0
    treesitter_probe.probe_treesitter_extras()
    assert treesitter_probe._PROBE_ATTEMPTS == 1
