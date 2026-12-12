"""Timing budgets — deliberately *not* a required check.

Cold start and plugin-load counts are wall-clock measurements on shared CI
hardware.  A slower runner is not a defect in this repository, and a required
check that fails for the runner's reasons teaches people to re-run until green.
So these tests live outside ``testpaths``: ``integration.yml`` and
``make arch-timing`` run them, the required gate does not.

The measurement is unchanged — the same budgets, the same subprocess probes.
Only the *gating* is separated from the correctness instruments in
``test_arch_boundaries.py``.  A timing regression still fails here, on a job
whose failure does not block a merge.

Run: python -m pytest tools/arch/test_arch_timing.py -q
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from amussis.tests._hermetic_state import child_sandbox_env

sys.path.insert(0, str(Path(__file__).resolve().parent))

from repo_root import repo_root  # noqa: E402

REPO = repo_root(__file__)

COLD_START_BUDGET_MS = {
    ("-m", "amussis", "--version"): 200.0,
    ("-m", "amussis", "--help"): 250.0,
}


def _time_min(args: tuple[str, ...], runs: int = 5) -> float:
    timings = []
    for _ in range(runs):
        start = time.perf_counter()
        proc = subprocess.run(
            [sys.executable, *args],
            cwd=REPO,
            env={**os.environ, **child_sandbox_env()},
            capture_output=True,
            text=True,
            timeout=120,
        )
        timings.append((time.perf_counter() - start) * 1000)
        assert proc.returncode == 0, proc.stderr[:500]
    return min(timings)


@pytest.mark.parametrize("args,budget", list(COLD_START_BUDGET_MS.items()))
def test_cold_start_within_budget(args, budget) -> None:
    elapsed = _time_min(args)
    assert elapsed < budget, f"{' '.join(args)} took {elapsed:.1f}ms > {budget}ms"


def test_import_cli_stays_lean() -> None:
    """`import amussis.cli` must not pull in language plugins."""
    code = (
        "import sys, amussis.cli;"
        "print(sum(1 for m in sys.modules if m.startswith('amussis.languages.')))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO,
        env={**os.environ, **child_sandbox_env()},
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr[:500]
    plugin_modules = int(proc.stdout.strip())
    assert plugin_modules < 40, (
        f"import amussis.cli loaded {plugin_modules} amussis.languages "
        "modules — parser construction is resolving plugins again"
    )
