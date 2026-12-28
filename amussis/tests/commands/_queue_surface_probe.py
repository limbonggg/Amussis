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
    status_out = run(root, tmp_path, "status").stdout
    plan_queue_out = run(root, tmp_path, "plan", "queue").stdout
    next_out = run(root, tmp_path, "next", "--count", "50").stdout
    payload = json.loads(
        run(root, tmp_path, "next", "--format", "json", "--count", "50").stdout
    )
    return status_out, plan_queue_out, next_out, payload


__all__ = ["capture_queue_surfaces", "run_surface_cli"]
