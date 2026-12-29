"""Shared queue-surface probes for command tests."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from pathlib import Path

from amussis.tests._cli_harness import run_cli


def run_surface_cli(
    root: Path,
    tmp_path: Path,
    *args: str,
    env_extra: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run one CLI surface against *root* through the shared harness."""
    return run_cli(tmp_path, root, *args, env_extra=env_extra, timeout=180)


def capture_queue_surfaces(
    run: Callable[..., subprocess.CompletedProcess[str]],
    root: Path,
    tmp_path: Path,
) -> tuple[str, str, str, dict]:
    """Capture status, plan queue, next and next-JSON queue views."""
    results = (
        run(root, tmp_path, "status"),
        run(root, tmp_path, "plan", "queue"),
        run(root, tmp_path, "next", "--count", "50"),
        run(root, tmp_path, "next", "--format", "json", "--count", "50"),
    )
    for result in results:
        assert result.returncode == 0, (
            f"queue surface failed ({result.returncode}):\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
    status_out, plan_queue_out, next_out, next_json = (r.stdout for r in results)
    return status_out, plan_queue_out, next_out, json.loads(next_json)


__all__ = ["capture_queue_surfaces", "run_surface_cli"]
