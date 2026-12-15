"""Deferred-stamp correction must precede the boundary pipeline decisions.

A scan peeked as deferred folds its scan count out of the lifecycle
count at merge time. When structural reconciliation then drains the
queue, the scan is the cycle boundary and the merge stamps are wrong:
the pipeline's subjective-currency check must already read the
corrected (boundary) lifecycle count, not the frozen peek-folded one,
or the synthesis decisions it gates (such as injecting
``workflow::create-plan``) are made against last cycle's count.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import amussis.app.commands.scan.plan_reconcile as reconcile_mod
import amussis.engine._plan.sync.workflow as workflow_mod
from amussis.engine._plan.schema import empty_plan
from amussis.engine._plan.schema.constants import WORKFLOW_CREATE_PLAN_ID
from amussis.engine._state.schema import empty_state
from amussis.engine.plan_ops import lifecycle_scan_count

# The merge wrote scan_count 6 with one deferred scan folded out, so the
# peek-folded lifecycle count is 5. Truth (queue drained) corrects the
# deferred counter to 0, making the lifecycle count 6.
_PEEK_FOLDED_COUNT = 5
_CORRECTED_COUNT = 6


def _drained_queue_state() -> dict:
    state = empty_state()
    state.pop("scan_count", None)
    state.pop("last_scan", None)
    state["strict_score"] = 85.0
    state["overall_score"] = 90.0
    state["objective_score"] = 88.0
    state["verified_strict_score"] = 80.0
    # One open objective issue remains unqueued: the objective backlog
    # the create-plan synthesis decision requires.
    state["work_items"] = {
        "complexity::src/app.py::7": {
            "id": "complexity::src/app.py::7",
            "detector": "complexity",
            "file": "src/app.py",
            "status": "open",
            "work_item_kind": "mechanical_defect",
            "origin": "scan",
            "tier": 2,
            "reopen_count": 0,
        }
    }
    # A scored dimension that is stale, so the subjective-currency check
    # falls through to the policy stale set when the postflight marker
    # matches the count it is handed.
    state["dimension_scores"] = {
        "Naming quality": {
            "score": 95.0,
            "strict": 95.0,
            "checks": 2,
            "failing": 0,
            "detectors": {
                "subjective_assessment": {
                    "dimension_key": "naming_quality",
                    "placeholder": False,
                },
            },
        }
    }
    state["subjective_assessments"] = {
        "naming_quality": {
            "score": 95.0,
            "source": "review",
            "needs_review_refresh": True,
            "assessed_at": "2026-01-01T00:00:00Z",
        }
    }
    # Peek-stamped by the merge: this scan counted as deferred.
    state["scan_metadata"] = {
        "source": "scan",
        "python": {
            "scan_path": ".",
            "last_scan": "2026-01-01T00:00:00Z",
            "scan_count": _CORRECTED_COUNT,
            "deferred_scans_since_boundary": 1,
            "last_deferred_scan": "2026-02-01T00:00:00Z",
        },
    }
    return state


def _drained_queue_plan(*, postflight_scan_count: int) -> dict:
    plan = empty_plan()
    # The only queued item is absent from the state, so structural
    # reconciliation supersedes it and the queue drains: truth is the
    # cycle boundary even though the peek predicted deferred.
    plan["queue_order"] = ["orphaned::mod.py::helper"]
    plan["plan_start_scores"] = {
        "strict": 70.0,
        "overall": 75.0,
        "objective": 72.0,
        "verified": 68.0,
    }
    plan["scan_count_at_plan_start"] = 1
    # Subjective review completed at an older count than either marker
    # below, so a currency check handed a count equal to the postflight
    # marker reaches the stale-dimension fallback and reports
    # not-current; handed any other count it reports current at once.
    plan["refresh_state"] = {
        "postflight_scan_completed_at_scan_count": postflight_scan_count,
        "subjective_review_completed_at_scan_count": 4,
    }
    return plan


def test_drain_scan_pipeline_decision_reads_corrected_lifecycle_count(
    tmp_path: Path, monkeypatch
) -> None:
    """The boundary pipeline sees the corrected count on a drain flip.

    The peek predicted deferred, so the merge folded this scan out of
    the lifecycle count. Structural reconciliation drains the queue,
    making this the boundary scan: the stamp correction must land
    before the pipeline's subjective-currency check reads the count,
    so the check compares the postflight marker (5) against the
    corrected count (6), reports the cycle current, and the
    create-plan synthesis item is injected on this scan.
    """
    (tmp_path / "plan.json").write_text(
        json.dumps(_drained_queue_plan(postflight_scan_count=_PEEK_FOLDED_COUNT)),
        encoding="utf-8",
    )
    state = _drained_queue_state()
    assert lifecycle_scan_count(state) == _PEEK_FOLDED_COUNT

    runtime = SimpleNamespace(
        state=state,
        state_path=tmp_path / "state.json",
        config={},
        force_rescan=False,
        deferred_scan=True,
        lang=SimpleNamespace(name="python"),
        state_baseline={"scan_metadata": {"source": "scan", "python": {}}},
    )

    # The currency check looks the count up in the workflow module's
    # namespace; recording there captures exactly what the pipeline
    # decision was handed (structural readers use other bindings).
    seen_counts: list[int] = []
    real_lifecycle_scan_count = workflow_mod.lifecycle_scan_count

    def _recording_lifecycle_scan_count(state_arg):
        count = real_lifecycle_scan_count(state_arg)
        seen_counts.append(count)
        return count

    monkeypatch.setattr(
        workflow_mod, "lifecycle_scan_count", _recording_lifecycle_scan_count
    )
    monkeypatch.setattr(
        reconcile_mod, "append_progression_event", lambda *a, **k: None
    )

    reconcile_mod.reconcile_plan_post_scan(runtime)

    saved = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))["plan"]
    # The decision saw the corrected count, never the frozen peek fold.
    assert seen_counts, "pipeline currency check never read the lifecycle count"
    assert set(seen_counts) == {_CORRECTED_COUNT}
    assert WORKFLOW_CREATE_PLAN_ID in saved["queue_order"]
    entry = state["scan_metadata"]["python"]
    assert entry["deferred_scans_since_boundary"] == 0
    assert entry["last_deferred_scan"] is None
    assert lifecycle_scan_count(state) == _CORRECTED_COUNT
    assert runtime.deferred_scan is False


def test_drain_scan_with_postflight_at_corrected_count_omits_synthesis(
    tmp_path: Path, monkeypatch
) -> None:
    """The same correction prevents a wrong synthesis injection.

    Here the postflight marker sits at the corrected count (6) and
    subjective review has not completed for it, with a stale
    dimension outstanding, so handing the check the corrected count
    reports the cycle not-current and no create-plan item is injected.
    Handed the frozen peek fold (5) instead, the marker mismatch alone
    would report current and inject on this drain scan.
    """
    (tmp_path / "plan.json").write_text(
        json.dumps(_drained_queue_plan(postflight_scan_count=_CORRECTED_COUNT)),
        encoding="utf-8",
    )
    state = _drained_queue_state()
    assert lifecycle_scan_count(state) == _PEEK_FOLDED_COUNT

    runtime = SimpleNamespace(
        state=state,
        state_path=tmp_path / "state.json",
        config={},
        force_rescan=False,
        deferred_scan=True,
        lang=SimpleNamespace(name="python"),
        state_baseline={"scan_metadata": {"source": "scan", "python": {}}},
    )

    seen_counts: list[int] = []
    real_lifecycle_scan_count = workflow_mod.lifecycle_scan_count

    def _recording_lifecycle_scan_count(state_arg):
        count = real_lifecycle_scan_count(state_arg)
        seen_counts.append(count)
        return count

    monkeypatch.setattr(
        workflow_mod, "lifecycle_scan_count", _recording_lifecycle_scan_count
    )
    monkeypatch.setattr(
        reconcile_mod, "append_progression_event", lambda *a, **k: None
    )

    reconcile_mod.reconcile_plan_post_scan(runtime)

    saved = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))["plan"]
    assert seen_counts, "pipeline currency check never read the lifecycle count"
    assert set(seen_counts) == {_CORRECTED_COUNT}
    assert WORKFLOW_CREATE_PLAN_ID not in saved["queue_order"]
    assert lifecycle_scan_count(state) == _CORRECTED_COUNT
    assert runtime.deferred_scan is False
