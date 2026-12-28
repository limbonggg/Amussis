"""Child-interpreter probe helpers shared by architecture instruments."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Sequence

from amussis.tests._hermetic_state import child_sandbox_env
from repo_root import repo_root

REPO = repo_root(__file__)


def run_python_probe(
    args: Sequence[str],
    *,
    timeout: int = 120,
) -> subprocess.CompletedProcess[str]:
    """Run the current interpreter with *args* in the repository root."""
    return subprocess.run(
        [sys.executable, *args],
        cwd=REPO,
        env={**os.environ, **child_sandbox_env()},
        capture_output=True,
        text=True,
        timeout=timeout,
    )
