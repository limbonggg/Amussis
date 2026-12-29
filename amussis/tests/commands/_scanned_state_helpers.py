"""Shared fixture builder for tests needing a state created by a real scan merge."""

from __future__ import annotations

from pathlib import Path

import amussis.app.commands.scan.workflow as workflow
from amussis.base.runtime_state import RuntimeContext, runtime_scope
from amussis.tests._scan_runtime_fixtures import (
    synthetic_scan_issue,
    synthetic_scan_runtime,
)


def make_scanned_state(root: Path) -> Path:
    """Merge one synthetic untested-module issue into *root* and return its state path."""
    state_dir = root / ".amussis"
    state_dir.mkdir(parents=True, exist_ok=True)
    source = root / "src" / "owner.py"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("def owner():\n    return 1\n", encoding="utf-8")
    state_path = state_dir / "state-python.json"
    runtime = synthetic_scan_runtime(state_path, root)
    issue = synthetic_scan_issue("owner", 2.0)
    with runtime_scope(RuntimeContext(project_root=root)):
        workflow.merge_scan_results(
            runtime, [issue], {"test_coverage": 10}, {"total_files": 1}
        )
    return state_path
