"""Shared scan fixtures for score-attribution tests."""

from __future__ import annotations

import amussis.engine._state.merge as merge_mod
from amussis.engine.contracts.issues import make_issue
from amussis.state import MergeScanOptions

SCAN_ONE_POTENTIALS = {"unused": 20, "cycles": 20, "dupes": 10}
SCAN_TWO_POTENTIALS = {"unused": 20, "cycles": 12, "dupes": 10}


def issue(detector: str, file: str, name: str) -> dict:
    return make_issue(
        detector,
        file,
        name,
        tier=3,
        confidence="medium",
        summary="synthetic finding",
    )


def scan_one() -> list[dict]:
    return (
        [issue("unused", "a.py", f"n{index}") for index in range(2)]
        + [issue("unused", "b.py", f"n{index}") for index in range(2)]
        + [issue("cycles", "billing/x.py", f"n{index}") for index in range(3)]
    )


def scan_two() -> list[dict]:
    return [issue("unused", "b.py", f"n{index}") for index in range(2)] + [
        issue("dupes", "dup.py", "n0")
    ]


def merge_scan(state: dict, issues: list[dict], **overrides) -> dict:
    options = {"lang": "python", "potentials": dict(SCAN_ONE_POTENTIALS)}
    options.update(overrides)
    return merge_mod.merge_scan(state, issues, MergeScanOptions(**options))
