"""The fast-scan path must not pay knip's 120 s ceiling.

``b31102e381`` made ``_knip_install_root`` walk up from the language source root
to the directory owning ``node_modules``, so a conventional layout
(``<root>/src`` + knip at ``<root>``) now really runs knip on every scan. The
``Dead exports`` phase was not marked ``slow``, so neither ``--skip-slow`` nor
``--profile ci`` could skip it: a fast scan paid the ceiling while stdout
printed "Fast scan — slow phases (duplicates) skipped".

Measured wall clock on conventional fixtures:

    fixture                 knip phase   scan wall
    9 files                 0.46 s       1.74 s
    401 files               0.69 s       3.41 s
    1501 files              0.78 s       5.27 s
    knip installed + hangs  120.01 s     121.57 s

These tests pin the wiring from the CLI flag to the phase list, on the real
TypeScript config rather than a stub.
"""

from __future__ import annotations

import amussis.app.commands.scan.helpers as scan_helpers_mod
from amussis.engine.planning import scan as plan_scan_mod
from amussis.languages.framework import make_lang_run
from amussis.languages.typescript import TypeScriptConfig

EXPORTS_LABEL = "Dead exports"


def _selected_labels(*, skip_slow: bool, profile: str | None) -> list[str]:
    """Reproduce the scan's own flag → phase-selection path for TypeScript."""
    cfg = TypeScriptConfig()
    resolved_profile = scan_helpers_mod.resolve_scan_profile(profile, cfg)
    include_slow = scan_helpers_mod.effective_include_slow(
        not skip_slow, resolved_profile
    )
    run = make_lang_run(cfg)
    selected = plan_scan_mod._select_phases(
        run, include_slow=include_slow, profile=resolved_profile
    )
    return [p.label for p in selected]


def test_default_scan_still_checks_dead_exports():
    """A default scan keeps its export coverage — skipping is opt-in."""
    assert EXPORTS_LABEL in _selected_labels(skip_slow=False, profile=None)


def test_skip_slow_scan_drops_the_knip_phase():
    """``--skip-slow`` must not pay knip's ceiling."""
    assert EXPORTS_LABEL not in _selected_labels(skip_slow=True, profile=None)


def test_ci_profile_drops_the_knip_phase():
    """``--profile ci`` resolves to no slow phases regardless of ``--skip-slow``."""
    assert EXPORTS_LABEL not in _selected_labels(skip_slow=False, profile="ci")
    assert EXPORTS_LABEL not in _selected_labels(skip_slow=True, profile="ci")


def test_objective_profile_keeps_the_knip_phase():
    """``--profile objective`` is not a fast profile and keeps export coverage."""
    assert EXPORTS_LABEL in _selected_labels(skip_slow=False, profile="objective")
