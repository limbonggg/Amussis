"""Shared scanned-project state fixtures for command tests."""

from __future__ import annotations

import json
from pathlib import Path

from amussis.engine._state.schema import empty_state


def scan_metadata(
    *, scan_count: int = 1, last_scan: str = "2026-01-01"
) -> dict[str, object]:
    return {
        "source": "scan",
        "python": {
            "scan_path": ".",
            "last_scan": last_scan,
            "scan_count": scan_count,
            "deferred_scans_since_boundary": 0,
            "last_deferred_scan": None,
        },
    }


def scanned_state(
    *, scan_count: int = 1, last_scan: str = "2026-01-01"
) -> dict:
    state = empty_state()
    state["scan_metadata"] = scan_metadata(
        scan_count=scan_count, last_scan=last_scan
    )
    return state


def write_state(root: Path, state: dict) -> Path:
    state_dir = root / ".amussis"
    state_dir.mkdir(parents=True, exist_ok=True)
    state_file = state_dir / "state.json"
    state_file.write_text(json.dumps(state), encoding="utf-8")
    return state_file
