"""Retained-memory bounds for the abstraction-economy scan."""

from __future__ import annotations

import os
import subprocess  # nosec B404
import sys
import tracemalloc
from pathlib import Path

from amussis.intelligence.review.context_holistic.budget import scan as scan_mod
from amussis.tests._hermetic_state import child_sandbox_env

_FILES = 600
_PEAK_CEILING_BYTES = 4 * 1024 * 1024
_REPO_ROOT = Path(__file__).resolve().parents[4]


def _synthetic_corpus(count: int) -> dict[str, str]:
    return {
        f"pkg/mod_{index}.py": (
            "from typing import Any, TypedDict\n\n"
            f"class Payload{index}(TypedDict):\n"
            "    name: str\n"
            "    count: int\n\n"
            f"def consume_{index}(payload: Payload{index}, data: dict[str, Any]) -> None:\n"
            '    payload.get("name")\n'
            '    payload.setdefault("count", 0)\n'
            "    return None\n\n"
            f"def wrapper_{index}(value):\n"
            f"    return target_{index}(value)\n"
        )
        for index in range(count)
    }


def _measure_scan_peak() -> int:
    """Run the abstraction scan in the current interpreter and return its peak."""
    corpus = _synthetic_corpus(_FILES)
    tracemalloc.start()
    try:
        scan_mod._abstractions_context(corpus)
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return peak


def test_abstractions_scan_peak_memory_does_not_scale_with_corpus() -> None:
    """The scan must not retain every parsed tree until the end of the pass.

    Full ``ast.Module`` objects dominate the old peak (~10 MB for 600 small
    files, linear in file count); compact per-file records keep it far below
    the ceiling. A fresh interpreter keeps process-wide interning from the
    rest of the test session out of the measured peak.
    """
    script = (
        "from amussis.tests.review.context."
        "test_context_holistic_budget_scan_memory import _measure_scan_peak\n"
        "print(_measure_scan_peak())\n"
    )
    completed = subprocess.run(  # nosec B603
        [sys.executable, "-c", script],
        env={**os.environ, **child_sandbox_env()},
        capture_output=True,
        text=True,
        check=True,
        cwd=_REPO_ROOT,
    )
    peak = int(completed.stdout.strip())
    assert peak < _PEAK_CEILING_BYTES, (
        f"abstraction scan peaked at {peak} bytes for {_FILES} files"
    )
