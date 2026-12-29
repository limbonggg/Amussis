"""Shared scan-merge fixture for reconciled-score tests."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from amussis.app.commands.scan.workflow import (
    ScanMergeResult,
    ScanRuntime,
    merge_scan_results,
)
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.engine._plan.persistence import load_plan, save_plan
from amussis.engine._plan.schema import empty_plan
from amussis.tests._scan_runtime_fixtures import (
    synthetic_scan_issue,
    synthetic_scan_runtime,
)


@contextmanager
def scan_runtime_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[ScanRuntime, dict, dict, dict]]:
    monkeypatch.chdir(tmp_path)
    skipped = synthetic_scan_issue("skipped_owner", 2.0)
    active = synthetic_scan_issue("active_owner", 3.0)
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "skipped_owner.py").write_text("def owner():\n    return 1\n")
    (src_dir / "active_owner.py").write_text("def owner():\n    return 1\n")
    state_dir = tmp_path / ".amussis"
    state_dir.mkdir()
    runtime = synthetic_scan_runtime(state_dir / "state.json", tmp_path)
    plan = empty_plan()
    plan["queue_order"] = [active["id"]]
    with runtime_scope(RuntimeContext(project_root=tmp_path)):
        yield runtime, plan, skipped, active


def run_merge(
    runtime: ScanRuntime, plan: dict, skipped: dict, active: dict
) -> tuple[ScanMergeResult, dict]:
    plan_path = runtime.state_path.parent / "plan.json"
    save_plan(plan, plan_path)
    result = merge_scan_results(
        runtime,
        [skipped, active],
        {"test_coverage": 10},
        {"total_files": 2},
    )
    return result, load_plan(plan_path)
