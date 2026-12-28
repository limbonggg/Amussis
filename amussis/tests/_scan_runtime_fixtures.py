"""Shared ScanRuntime fixtures for scan merge and expiry tests."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from amussis.app.commands.scan.workflow_reporting import ScanRuntime
from amussis.base.config import ConfigView
from amussis.engine._state.schema import empty_state
from amussis.engine.contracts.issues import make_issue
from amussis.languages.framework import make_lang_run
from amussis.languages.python import PythonConfig


def synthetic_scan_runtime(state_path: Path, root: Path) -> ScanRuntime:
    """Build the full-profile Python ScanRuntime shared by scan-merge fixtures."""
    config = {"ignore": [], "needs_rescan": False}
    return ScanRuntime(
        args=SimpleNamespace(force_resolve=False),
        state_path=state_path,
        state=empty_state(),
        path=root,
        config=config,
        settings=ConfigView.from_mapping(config),
        lang=make_lang_run(PythonConfig()),
        lang_label="",
        profile="full",
        effective_include_slow=True,
        zone_overrides=None,
    )


def synthetic_scan_issue(name: str, weight: float) -> dict:
    """One synthetic untested-module issue for a scan-merge fixture."""
    return make_issue(
        "test_coverage",
        f"src/{name}.py",
        "untested_module",
        tier=3,
        confidence="high",
        summary="Synthetic owner has no direct mapping",
        detail={"kind": "untested_module", "loc": 40, "loc_weight": weight},
    )


def expiry_scan_runtime(state_path: Path, tmp_path: Path, state: dict) -> ScanRuntime:
    """Build the minimal full-profile ScanRuntime used by expiry tests."""
    config = {
        "ignore": [],
        "needs_rescan": False,
        "holistic_max_age_days": 30,
    }
    return ScanRuntime(
        args=SimpleNamespace(force_resolve=False),
        state_path=state_path,
        state=state,
        path=tmp_path,
        config=config,
        settings=ConfigView.from_mapping(config),
        lang=None,
        lang_label="",
        profile="full",
        effective_include_slow=True,
        zone_overrides=None,
    )
