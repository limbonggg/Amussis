"""Shared boilerplate-entry fixtures for language framework tests."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import amussis.languages._framework.base.shared_phases_review as review_mod
from amussis.engine.detectors.jscpd_adapter import JscpdResult


def rust_boilerplate_entries() -> list[dict]:
    """Two boilerplate Rust clusters at window sizes 7 and 8."""
    return [
        {
            "id": f"cluster-{window}",
            "distinct_files": 2,
            "window_size": window,
            "sample": ["x = 1"],
            "locations": [
                {"file": "src/a.rs", "line": 1},
                {"file": "src/b.rs", "line": 2},
            ],
        }
        for window in (7, 8)
    ]


def run_rust_boilerplate_phase(
    monkeypatch: pytest.MonkeyPatch, lang: Any
) -> list[dict]:
    """Run the boilerplate phase against the shared Rust fixture entries."""
    monkeypatch.setattr(
        review_mod,
        "detect_with_jscpd_result",
        lambda _path: JscpdResult(entries=rust_boilerplate_entries()),
    )
    issues, _potentials = review_mod.phase_boilerplate_duplication(Path("."), lang)
    return issues
