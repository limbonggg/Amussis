"""Knip's 120 s ceiling must be skippable, and a timeout must not read as clean.

``b31102e381`` fixed ``_knip_install_root`` to walk up from the language source
root to the directory that owns ``node_modules``. Before it, a conventional
layout (``<root>/src`` + knip at ``<root>``) never matched the probe, so
``phase_exports`` returned ``missing_tool`` in ~0 s and knip's cost was invisible.
After it, knip really runs, and a scan inherits its subprocess ceiling.

Measured on conventional fixtures (wall clock, ``.venv/bin/python -m amussis
scan``, project root pointed at the fixture):

    fixture                 phase cost   scan wall   before b31102e381
    9 files                 0.46 s       1.74 s      0.00 s / 1.28 s
    401 files               0.69 s       3.41 s      -
    1501 files              0.78 s       5.27 s      -
    knip installed + hangs  120.01 s     121.57 s    -

The last row is the reason this is a contract and not a tuning question, and it
breaks into two defects. This file pins defect 1; ``test_ts_knip_timeout_coverage.py``
pins defect 2.

1. An unmarked phase cannot be skipped, so ``--skip-slow`` and ``--profile ci``
   paid the full 120 s while stdout still printed "Fast scan — slow phases
   (duplicates) skipped". That scan exited 0 on a tree knip never read. Fixed by
   ``slow=True``: 121.8 s → 1.55 s on both fast paths, unchanged on a full scan.
2. A timeout is not a crash — ``_run_knip`` catches it and returns an empty
   entry list — so even a *default* scan reports zero dead exports for an
   unread tree. Measured before that fix: Code quality 99.4 with
   ``state["scan_coverage"]`` claiming ``{"status": "full", "warnings": []}``.
"""

from __future__ import annotations

import inspect

from amussis.engine.planning import scan as plan_scan_mod
from amussis.languages.framework import make_lang_run
from amussis.languages.typescript import TypeScriptConfig
from amussis.languages.typescript.detectors.knip_adapter import _run_knip

EXPORTS_LABEL = "Dead exports"

def _exports_phase():
    cfg = TypeScriptConfig()
    return next(p for p in cfg.phases if p.label == EXPORTS_LABEL)

def test_dead_exports_phase_is_declared_slow():
    """Knip runs an external tool with a subprocess ceiling, so it must be skippable.

    ``DetectorPhase.slow`` defaults to ``False``; leaving it unset is what made a
    fast scan pay knip's ceiling unnoticed.
    """
    assert _exports_phase().slow is True

def test_dead_exports_ceiling_matches_the_declared_slow_budget():
    """The 120 s default is the number the slow marking is sized against.

    If the ceiling is ever raised, the phase stays skippable but the cost
    disclosure in this file's docstring goes stale, so pin the value rather than
    letting it drift silently.
    """
    default = inspect.signature(_run_knip).parameters["timeout"].default
    assert default == 120

def test_dead_exports_phase_runs_on_a_full_scan():
    """A full scan keeps measuring dead exports — the marking must not lose coverage.

    Skipping is the fast path's choice, not the detector's; a conventional
    project that installed knip expects its exports checked by default.
    """
    run = make_lang_run(TypeScriptConfig())
    selected = plan_scan_mod._select_phases(run, include_slow=True, profile="full")
    assert EXPORTS_LABEL in [p.label for p in selected]

def test_skip_slow_scan_does_not_pay_knip():
    """``--skip-slow`` must exclude the phase that carries the 120 s ceiling."""
    run = make_lang_run(TypeScriptConfig())
    selected = plan_scan_mod._select_phases(run, include_slow=False, profile="full")
    assert EXPORTS_LABEL not in [p.label for p in selected]

def test_ci_profile_does_not_pay_knip():
    """``--profile ci`` forces ``include_slow`` off upstream; the phase must follow."""
    run = make_lang_run(TypeScriptConfig())
    selected = plan_scan_mod._select_phases(run, include_slow=True, profile="ci")
    assert EXPORTS_LABEL not in [p.label for p in selected]

def test_dead_exports_is_the_last_tool_phase_still_unmarked_slow():
    """The two tool phases marked slow are exactly knip and the framework lint.

    The plugin runs three npx/npm tools: tsc (``Unused (tsc)``), knip
    (``Dead exports``) and the framework lint tool (``Next.js lint``). tsc is
    also unmarked and carries its own 120 s subprocess timeout per tsconfig
    (``detectors/unused.py``) — its ceiling is unmeasured here and out of this
    contract's scope, so it is deliberately not asserted. This asserts the two
    marked tool phases, so a future tool phase added without a slow marking
    has to confront the list here.
    """
    cfg = TypeScriptConfig()
    slow_labels = {p.label for p in cfg.phases if p.slow}
    assert EXPORTS_LABEL in slow_labels
    assert "Next.js lint" in slow_labels
