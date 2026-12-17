"""Narrowing the persisted scan scope must disclose loudly in scan output.

A subdir re-scan repoints ``scan_path`` away from the previous scope. The
carried findings outside the new scope stay counted in the headline (see
``test_partial_scope_headline``), but the repoint itself is a scope-change
operation: the scan output must name the old and new scopes and the carried
count, not leave the discovery to a later ``status`` render.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from amussis.app.commands.scan import workflow_reporting
from amussis.app.commands.scan.workflow import ScanRuntime, merge_scan_results
from amussis.app.commands.scan.workflow_reporting import (
    print_scope_narrowing_disclosure,
    scope_narrowing_disclosure,
)
from amussis.base.config import ConfigView
from amussis.state import empty_state


def test_narrowing_from_root_discloses_prev_new_and_carried_count() -> None:
    message = scope_narrowing_disclosure(".", "src/sub", carried_open=785)
    assert message is not None
    assert ". -> src/sub" in message
    assert "785" in message
    assert "still counted" in message


def test_narrowing_into_subdirectory_discloses() -> None:
    message = scope_narrowing_disclosure("src", "src/sub", carried_open=3)
    assert message is not None
    assert "src -> src/sub" in message


def test_same_scope_widening_disjoint_and_first_scan_stay_silent() -> None:
    assert scope_narrowing_disclosure(".", ".", carried_open=5) is None
    assert scope_narrowing_disclosure("src/sub", ".", carried_open=5) is None
    assert scope_narrowing_disclosure("src", "docs", carried_open=5) is None
    assert scope_narrowing_disclosure(None, "src", carried_open=5) is None
    assert scope_narrowing_disclosure("src/sub", "src", carried_open=5) is None


def test_disclosure_prints_to_scan_output(capsys) -> None:
    print_scope_narrowing_disclosure("Scan scope narrowed: . -> src/sub. 2 open findings")
    out = capsys.readouterr().out
    assert "Scan scope narrowed: . -> src/sub" in out
    print_scope_narrowing_disclosure(None)
    assert capsys.readouterr().out == ""


class _FakeLang:
    name = "python"
    zone_map = None
    semantic_corrections = {}
    external_test_file_count = 0

    def __init__(self) -> None:
        self.detector_coverage: dict = {}
        self.coverage_warnings: list = []


def _runtime_with_carried() -> ScanRuntime:
    state = empty_state()
    state["scan_path"] = "."
    state["work_items"] = {
        f"out-{i}": {
            "id": f"out-{i}",
            "file": f"src/out{i}.py",
            "detector": "smells",
            "status": "open",
            "confidence": "high",
            "tier": 3,
            "summary": "x",
            "zone": "production",
        }
        for i in range(3)
    }
    return ScanRuntime(
        args=argparse.Namespace(force_resolve=False),
        state_path=None,
        state=state,
        path=Path("src/sub"),
        config={},
        settings=ConfigView.from_mapping(),
        lang=_FakeLang(),
        lang_label="python",
        profile="full",
        effective_include_slow=False,
        zone_overrides=None,
    )


def test_merge_result_carries_narrowing_disclosure(monkeypatch) -> None:
    runtime = _runtime_with_carried()

    def fake_merge_scan(state, issues, options=None):
        return {
            "new": 0,
            "auto_resolved": 0,
            "reopened": 0,
            "total_current": 0,
            "suspect_detectors": [],
            "chronic_reopeners": [],
            "skipped_other_lang": 0,
            "resolved_out_of_scope": 0,
            "ignored": 0,
            "ignore_patterns": 0,
            "raw_issues": 0,
            "suppressed_pct": 0.0,
        }

    monkeypatch.setattr(workflow_reporting, "merge_scan", fake_merge_scan)
    monkeypatch.setattr(
        workflow_reporting,
        "mutate_state",
        lambda fn, path=None, **kwargs: fn(runtime.state),
    )
    monkeypatch.setattr(workflow_reporting, "save_state", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        workflow_reporting, "_reconcile_plan_post_scan", lambda rt, **kwargs: None
    )
    monkeypatch.setattr(workflow_reporting, "get_exclusions", lambda: ())
    monkeypatch.setattr(
        workflow_reporting, "get_project_root", lambda: Path("/tmp/project")
    )
    monkeypatch.setattr(workflow_reporting, "rel", lambda p: "src/sub")
    monkeypatch.setattr(
        workflow_reporting, "load_scan_false_positive_skip_ids", lambda path: frozenset()
    )

    result = merge_scan_results(runtime, [], {"smells": 4}, None)

    assert result.scope_disclosure is not None
    assert ". -> src/sub" in result.scope_disclosure
    assert "3 open findings" in result.scope_disclosure
    assert "still counted" in result.scope_disclosure
