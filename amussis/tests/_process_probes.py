"""Isolated child-interpreter probes shared by import and determinism tests."""

from __future__ import annotations

import json
import os
import subprocess  # nosec B404
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from amussis.tests._hermetic_state import child_sandbox_env

REPO_ROOT = Path(__file__).resolve().parents[2]


def run_probe_script(
    script: str,
    *,
    cwd: Path = REPO_ROOT,
    env_extra: Mapping[str, str] | None = None,
    python_args: Sequence[str] = (),
    timeout: float | None = 60,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    """Run *script* in an isolated child interpreter and return its result.

    The child inherits the test process environment plus the hermetic
    sandbox marker so the repository's spawn guard accepts an in-checkout
    import probe. ``check=True`` raises with the captured output on a
    non-zero exit so a crashing probe stays diagnosable; ``check=False``
    lets a caller assert on the return code with combined output.
    """
    env = {**os.environ, **child_sandbox_env()}
    if env_extra is not None:
        env.update(env_extra)
    completed = subprocess.run(  # nosec B603
        [sys.executable, *python_args, "-c", script],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        stdin=subprocess.DEVNULL,
        check=False,
    )
    if check and completed.returncode != 0:
        raise RuntimeError(
            f"probe failed with exit {completed.returncode}:\n"
            f"{completed.stdout}{completed.stderr}"
        )
    return completed


def run_json_under_hash_seeds(
    script: str, seeds: Sequence[str] = ("0", "1", "2", "3")
) -> list[tuple[str, Any]]:
    """Run *script* once per ``PYTHONHASHSEED`` and parse its JSON output."""
    outputs: list[tuple[str, Any]] = []
    for seed in seeds:
        env_extra = {
            "PYTHONHASHSEED": seed,
            "PYTHONPATH": (
                str(REPO_ROOT) + os.pathsep + os.environ.get("PYTHONPATH", "")
            ),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        result = run_probe_script(
            script,
            env_extra=env_extra,
            python_args=("-B",),
            timeout=60,
            check=False,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        try:
            payload = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise AssertionError(
                f"probe output for seed {seed} is not JSON:\n{result.stdout}"
            ) from exc
        outputs.append((seed, payload))
    return outputs
