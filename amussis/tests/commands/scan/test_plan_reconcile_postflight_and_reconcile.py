"""Direct tests for postflight refresh and full plan reconciliation paths."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.app.commands.scan.plan_reconcile as reconcile_mod
import amussis.engine._plan.sync.post_scan as post_scan_mod
from amussis.app.commands.helpers.queue_progress import QueueBreakdown
from amussis.app.commands.scan import workflow_reporting
from amussis.app.commands.scan.workflow import ScanRuntime, merge_scan_results
from amussis.base.config import ConfigView
from amussis.engine._plan.operations.workflow_resolution import scan_gate_status
from amussis.engine._plan.schema import empty_plan
from amussis.engine._work_queue.core import QueueBuildOptions, build_work_queue
from amussis.engine.contracts.state_reads import (
    scan_metadata_by_lang,
    scan_profile_of,
)
from amussis.engine._state.merge_history import _record_scan_metadata
from amussis.engine._state.progression import load_progression
from amussis.engine._state.schema import empty_state
from amussis.engine.plan_ops import lifecycle_scan_count
from amussis.engine.plan_state import PlanLoadStatus, load_plan, save_plan

from amussis.tests.commands.scan.test_plan_reconcile import (
    _make_issue,
    _make_state,
    _runtime,
)


class TestClearPlanStartScoresIfQueueEmpty:

    def test_returns_false_when_no_start_scores(self):
        plan = empty_plan()
        state = _make_state()
        assert reconcile_mod._clear_plan_start_scores_if_queue_empty(state, plan) is False

    def test_clears_and_copies_to_state(self, monkeypatch):
        plan = empty_plan()
        plan["plan_start_scores"] = {
            "strict": 80.0, "overall": 85.0,
            "objective": 82.0, "verified": 78.0,
        }
        state = _make_state()

        monkeypatch.setattr(
            "amussis.app.commands.helpers.queue_progress.plan_aware_queue_breakdown",
            lambda s, p: QueueBreakdown(queue_total=0, lifecycle_phase="execution"),
        )
        result = reconcile_mod._clear_plan_start_scores_if_queue_empty(state, plan)
        assert result is True
        assert plan["plan_start_scores"] == {}
        assert state["_plan_start_scores_for_reveal"]["strict"] == 80.0

    def test_preserves_communicate_score_sentinel_when_cycle_drains(self, monkeypatch):
        plan = empty_plan()
        plan["plan_start_scores"] = {
            "strict": 80.0,
            "overall": 85.0,
            "objective": 82.0,
            "verified": 78.0,
        }
        plan["previous_plan_start_scores"] = {"strict": 70.0}
        plan["create_plan_resolved_this_cycle"] = True
        state = _make_state()

        monkeypatch.setattr(
            "amussis.app.commands.helpers.queue_progress.plan_aware_queue_breakdown",
            lambda s, p: QueueBreakdown(
                queue_total=0,
                lifecycle_phase="execution",
            ),
        )

        result = reconcile_mod._clear_plan_start_scores_if_queue_empty(state, plan)

        assert result is True
        assert plan["plan_start_scores"] == {}
        assert plan["previous_plan_start_scores"] == {"strict": 70.0}
        assert "create_plan_resolved_this_cycle" not in plan

    def test_does_not_clear_when_queue_has_items(self, monkeypatch):
        plan = empty_plan()
        plan["plan_start_scores"] = {
            "strict": 80.0, "overall": 85.0,
            "objective": 82.0, "verified": 78.0,
        }
        state = _make_state()

        monkeypatch.setattr(
            "amussis.app.commands.helpers.queue_progress.plan_aware_queue_breakdown",
            lambda s, p: QueueBreakdown(
                queue_total=5, subjective=2, objective_backlog=3,
                lifecycle_phase="execution",
            ),
        )
        result = reconcile_mod._clear_plan_start_scores_if_queue_empty(state, plan)
        assert result is False
        assert plan["plan_start_scores"]["strict"] == 80.0

    def test_clears_when_only_subjective_items_remain(self, monkeypatch):
        """Plan-start scores clear when only subjective items remain.

        score_display_mode sees objective_actionable=0 + queue_total=3 →
        PHASE_TRANSITION (not FROZEN), so the cycle clears.
        """
        plan = empty_plan()
        plan["plan_start_scores"] = {
            "strict": 80.0, "overall": 85.0,
            "objective": 82.0, "verified": 78.0,
        }
        state = _make_state()

        monkeypatch.setattr(
            "amussis.app.commands.helpers.queue_progress.plan_aware_queue_breakdown",
            lambda s, p: QueueBreakdown(queue_total=3, subjective=3, lifecycle_phase="execution"),
        )
        result = reconcile_mod._clear_plan_start_scores_if_queue_empty(state, plan)
        assert result is True
        assert plan["plan_start_scores"] == {}
        assert state["_plan_start_scores_for_reveal"]["strict"] == 80.0

    def test_swallows_queue_breakdown_exception(self, monkeypatch):
        plan = empty_plan()
        plan["plan_start_scores"] = {"strict": 80.0}
        state = _make_state()

        def _raise(s, p):
            raise OSError("disk read failed")

        monkeypatch.setattr(
            "amussis.app.commands.helpers.queue_progress.plan_aware_queue_breakdown",
            _raise,
        )
        result = reconcile_mod._clear_plan_start_scores_if_queue_empty(state, plan)
        assert result is False
        assert plan["plan_start_scores"]["strict"] == 80.0


class TestSyncPostflightScanCompletionAndLog:

    def test_marks_scan_complete_when_objective_queue_is_drained(self, monkeypatch):
        plan = empty_plan()
        state = _make_state(scan_count=7)

        monkeypatch.setattr(
            "amussis.app.commands.helpers.queue_progress.plan_aware_queue_breakdown",
            lambda s, p: QueueBreakdown(queue_total=2, subjective=2),
        )
        changed = reconcile_mod._sync_postflight_scan_completion_and_log(plan, state)

        assert changed is True
        assert plan["refresh_state"]["postflight_scan_completed_at_scan_count"] == 7
        log_actions = [entry["action"] for entry in plan["execution_log"]]
        assert "complete_postflight_scan" in log_actions

    def test_does_not_mark_complete_when_deferred_backlog_exists(self, monkeypatch):
        plan = empty_plan()
        plan["skipped"] = {"issue-1": {"kind": "temporary"}}
        state = _make_state(scan_count=7)

        monkeypatch.setattr(
            "amussis.app.commands.helpers.queue_progress.plan_aware_queue_breakdown",
            lambda s, p: QueueBreakdown(queue_total=1, subjective=1),
        )
        changed = reconcile_mod._sync_postflight_scan_completion_and_log(plan, state)

        assert changed is False
        assert plan["refresh_state"] == {}


class TestRefreshPlanStartBaseline:

    def test_refresh_clears_only_scan_gate_waiver_and_preserves_sentinels(self):
        plan = empty_plan()
        plan["plan_start_scores"] = {
            "strict": 50.0,
            "overall": 51.0,
            "objective": 52.0,
            "verified": 53.0,
        }
        plan["previous_plan_start_scores"] = {"strict": 40.0}
        plan["create_plan_resolved_this_cycle"] = True
        plan["scan_gate_skipped"] = True
        plan["scan_count_at_plan_start"] = 2
        state = _make_state(
            strict_score=86.4,
            overall_score=88.2,
            objective_score=87.1,
            verified_strict_score=84.0,
            scan_count=5,
        )

        changed = reconcile_mod._refresh_plan_start_baseline(plan, state)

        assert changed is True
        assert plan["plan_start_scores"] == {
            "strict": 86.4,
            "overall": 88.2,
            "objective": 87.1,
            "verified": 84.0,
        }
        assert plan["previous_plan_start_scores"] == {"strict": 40.0}
        assert plan["create_plan_resolved_this_cycle"] is True
        assert "scan_gate_skipped" not in plan
        assert plan["scan_count_at_plan_start"] == 5

    def test_does_not_overwrite_the_baseline_from_an_unmeasured_state(self):
        """A real baseline must survive a reconcile against a
        ``plan_reconstruction`` state: the seeded ``0`` placeholders are not a
        measurement, and persisting them was the zero-baseline corruption.
        """
        plan = empty_plan()
        plan["plan_start_scores"] = {
            "strict": 82.0,
            "overall": 83.0,
            "objective": 81.0,
            "verified": 80.0,
        }
        state = _make_state(
            scanned=False, strict_score=0.0, overall_score=0.0
        )

        changed = reconcile_mod._refresh_plan_start_baseline(plan, state)

        assert changed is False
        assert plan["plan_start_scores"]["strict"] == 82.0


class TestReconcilePlanPostScan:

    def test_saves_when_superseded_issues_detected(self, monkeypatch):
        plan = empty_plan()
        plan["queue_order"] = ["issue-1", "issue-2"]
        plan["overrides"] = {"issue-1": {"issue_id": "issue-1"}}
        state = _make_state(issues={
            "issue-2": _make_issue(status="open"),
        })

        saved: list[dict] = []
        monkeypatch.setattr(
            post_scan_mod,
            "resolve_plan_load_status",
            lambda _path=None: PlanLoadStatus(plan=plan, degraded=False),
        )
        monkeypatch.setattr(post_scan_mod, "save_state", lambda state, _path=None, **_kwargs: saved.append(state["plan"]))

        reconcile_mod.reconcile_plan_post_scan(_runtime(state=state))

        assert len(saved) == 1
        assert "issue-1" in saved[0]["superseded"]
        assert "issue-1" not in saved[0]["queue_order"]
        assert "issue-2" in saved[0]["queue_order"]

    def test_does_not_save_when_nothing_changed(self, monkeypatch):
        """Empty-boundary scans persist post-flight completion metadata once."""
        plan = empty_plan()
        plan["queue_order"] = ["workflow::communicate-score"]
        state = _make_state()

        saved: list[dict] = []
        monkeypatch.setattr(
            post_scan_mod,
            "resolve_plan_load_status",
            lambda _path=None: PlanLoadStatus(plan=plan, degraded=False),
        )
        monkeypatch.setattr(post_scan_mod, "save_state", lambda state, _path=None, **_kwargs: saved.append(state["plan"]))

        reconcile_mod.reconcile_plan_post_scan(_runtime(state=state))
        assert len(saved) == 1
        assert saved[0]["refresh_state"]["postflight_scan_completed_at_scan_count"] == 1

    def test_swallows_load_plan_exception(self, monkeypatch):
        monkeypatch.setattr(
            post_scan_mod, "resolve_plan_load_status",
            lambda _path=None: (_ for _ in ()).throw(OSError("boom")),
        )
        assert reconcile_mod.reconcile_plan_post_scan(_runtime()) is None

    def test_swallows_save_plan_exception(self, monkeypatch):
        plan = empty_plan()
        plan["queue_order"] = ["issue-1"]
        plan["overrides"] = {"issue-1": {"issue_id": "issue-1"}}
        state = _make_state(issues={
            "issue-1": _make_issue(status="resolved"),
        })

        monkeypatch.setattr(
            post_scan_mod,
            "resolve_plan_load_status",
            lambda _path=None: PlanLoadStatus(plan=plan, degraded=False),
        )
        monkeypatch.setattr(post_scan_mod, "save_state",
                            lambda state, _path=None, **_kwargs: (_ for _ in ()).throw(OSError("disk full")))

        assert reconcile_mod.reconcile_plan_post_scan(_runtime(state=state)) is None

    def test_resurface_claim_is_gated_on_the_save(self, monkeypatch, capsys):
        """A failed plan save must not announce a resurface it did not persist."""
        plan = empty_plan()
        plan["queue_order"] = ["issue-1"]
        plan["skipped"] = {
            "issue-1": {
                "issue_id": "issue-1",
                "kind": "temporary",
                "reason": None,
                "note": None,
                "attestation": None,
                "created_at": "2026-01-01T00:00:00Z",
                "review_after": 1,
                "skipped_at_scan": 0,
            }
        }
        state = _make_state(issues={"issue-1": _make_issue(status="open")})

        monkeypatch.setattr(
            post_scan_mod,
            "resolve_plan_load_status",
            lambda _path=None: PlanLoadStatus(plan=plan, degraded=False),
        )
        monkeypatch.setattr(
            post_scan_mod, "save_state",
            lambda state, _path=None, **_kwargs: (_ for _ in ()).throw(OSError("disk full")),
        )

        reconcile_mod.reconcile_plan_post_scan(_runtime(state=state))

        assert "re-surfaced" not in capsys.readouterr().out

    def test_resurface_claim_is_printed_when_the_save_succeeds(
        self, monkeypatch, capsys
    ):
        """The gate must not silence a resurface that was actually persisted."""
        plan = empty_plan()
        plan["queue_order"] = ["issue-1"]
        plan["skipped"] = {
            "issue-1": {
                "issue_id": "issue-1",
                "kind": "temporary",
                "reason": None,
                "note": None,
                "attestation": None,
                "created_at": "2026-01-01T00:00:00Z",
                "review_after": 1,
                "skipped_at_scan": 0,
            }
        }
        state = _make_state(issues={"issue-1": _make_issue(status="open")})

        monkeypatch.setattr(
            post_scan_mod,
            "resolve_plan_load_status",
            lambda _path=None: PlanLoadStatus(plan=plan, degraded=False),
        )
        monkeypatch.setattr(post_scan_mod, "save_state", lambda state, _path=None, **_kwargs: None)

        reconcile_mod.reconcile_plan_post_scan(_runtime(state=state))

        assert "1 skipped item(s) re-surfaced" in capsys.readouterr().out

    def test_marks_postflight_scan_on_empty_plan(self, monkeypatch):
        plan = empty_plan()
        state = _make_state(
            strict_score=85.0, overall_score=90.0,
            objective_score=88.0, verified_strict_score=80.0,
        )

        saved: list[dict] = []
        monkeypatch.setattr(
            post_scan_mod,
            "resolve_plan_load_status",
            lambda _path=None: PlanLoadStatus(plan=plan, degraded=False),
        )
        monkeypatch.setattr(post_scan_mod, "save_state", lambda state, _path=None, **_kwargs: saved.append(state["plan"]))

        reconcile_mod.reconcile_plan_post_scan(_runtime(state=state))

        assert len(saved) == 1
        assert isinstance(saved[0]["plan_start_scores"].get("strict"), float)
        assert saved[0]["refresh_state"]["postflight_scan_completed_at_scan_count"] == 1

    def test_force_rescan_marks_postflight_scan_complete(self, monkeypatch):
        plan = empty_plan()
        plan["queue_order"] = ["workflow::run-scan"]
        plan["plan_start_scores"] = {
            "strict": 50.0,
            "overall": 51.0,
            "objective": 52.0,
            "verified": 53.0,
        }
        plan["scan_count_at_plan_start"] = 2
        state = _make_state(
            strict_score=86.4,
            overall_score=88.2,
            objective_score=87.1,
            verified_strict_score=84.0,
            scan_count=5,
        )

        saved: list[dict] = []
        monkeypatch.setattr(
            post_scan_mod,
            "resolve_plan_load_status",
            lambda _path=None: PlanLoadStatus(plan=plan, degraded=False),
        )
        monkeypatch.setattr(post_scan_mod, "save_state", lambda state, _path=None, **_kwargs: saved.append(state["plan"]))

        reconcile_mod.reconcile_plan_post_scan(_runtime(state=state, force_rescan=True))

        assert len(saved) == 1
        assert saved[0]["plan_start_scores"] == {
            "strict": 86.4,
            "overall": 88.2,
            "objective": 87.1,
            "verified": 84.0,
        }
        assert saved[0]["scan_count_at_plan_start"] == 5
        assert saved[0]["refresh_state"]["postflight_scan_completed_at_scan_count"] == 5

    def test_force_rescan_carries_forward_subjective_review_marker(self, monkeypatch):
        plan = empty_plan()
        plan["queue_order"] = ["workflow::run-scan"]
        plan["plan_start_scores"] = {
            "strict": 50.0,
            "overall": 51.0,
            "objective": 52.0,
            "verified": 53.0,
        }
        plan["refresh_state"] = {
            "lifecycle_phase": "plan",
            "postflight_scan_completed_at_scan_count": 5,
            "subjective_review_completed_at_scan_count": 5,
        }
        state = _make_state(
            strict_score=86.4,
            overall_score=88.2,
            objective_score=87.1,
            verified_strict_score=84.0,
            scan_count=6,
        )

        saved: list[dict] = []
        monkeypatch.setattr(
            post_scan_mod,
            "resolve_plan_load_status",
            lambda _path=None: PlanLoadStatus(plan=plan, degraded=False),
        )
        monkeypatch.setattr(post_scan_mod, "save_state", lambda state, _path=None, **_kwargs: saved.append(state["plan"]))

        reconcile_mod.reconcile_plan_post_scan(_runtime(state=state, force_rescan=True))

        assert len(saved) == 1
        assert saved[0]["refresh_state"]["subjective_review_completed_at_scan_count"] == 6
        assert saved[0]["refresh_state"]["postflight_scan_completed_at_scan_count"] == 6

    def test_force_rescan_outside_plan_mode_does_not_carry_forward_review_marker(
        self, monkeypatch
    ):
        plan = empty_plan()
        plan["queue_order"] = ["workflow::run-scan"]
        plan["plan_start_scores"] = {
            "strict": 50.0,
            "overall": 51.0,
            "objective": 52.0,
            "verified": 53.0,
        }
        plan["refresh_state"] = {
            "lifecycle_phase": "execute",
            "postflight_scan_completed_at_scan_count": 5,
            "subjective_review_completed_at_scan_count": 5,
        }
        state = _make_state(
            strict_score=86.4,
            overall_score=88.2,
            objective_score=87.1,
            verified_strict_score=84.0,
            scan_count=6,
        )

        saved: list[dict] = []
        monkeypatch.setattr(
            post_scan_mod,
            "resolve_plan_load_status",
            lambda _path=None: PlanLoadStatus(plan=plan, degraded=False),
        )
        monkeypatch.setattr(post_scan_mod, "save_state", lambda state, _path=None, **_kwargs: saved.append(state["plan"]))

        reconcile_mod.reconcile_plan_post_scan(_runtime(state=state, force_rescan=True))

        assert len(saved) == 1
        assert saved[0]["refresh_state"]["subjective_review_completed_at_scan_count"] == 5
        assert saved[0]["refresh_state"]["postflight_scan_completed_at_scan_count"] == 6

    def test_force_rescan_with_objective_backlog_injects_stale_reviews(self, monkeypatch):
        plan = empty_plan()
        plan["queue_order"] = ["workflow::run-scan"]
        plan["plan_start_scores"] = {
            "strict": 70.0,
            "overall": 71.0,
            "objective": 72.0,
            "verified": 69.0,
        }
        plan["refresh_state"] = {"postflight_scan_completed_at_scan_count": 5}
        plan["subjective_defer_meta"] = {
            "deferred_review_ids": ["subjective::design_coherence"],
        }
        state = _make_state(
            issues={
                "smells::src/app.py::abc123": _make_issue(
                    detector="smells",
                    file="src/app.py",
                    status="open",
                ),
            },
            strict_score=86.4,
            overall_score=88.2,
            objective_score=87.1,
            verified_strict_score=84.0,
            scan_count=5,
        )
        state["dimension_scores"] = {
            "design_coherence": {
                "score": 70.0,
                "strict": 70.0,
                "checks": 1,
                "failing": 0,
                "detectors": {
                    "subjective_assessment": {
                        "dimension_key": "design_coherence",
                        "placeholder": False,
                    }
                },
            }
        }
        state["subjective_assessments"] = {
            "design_coherence": {
                "score": 70.0,
                "needs_review_refresh": True,
                "refresh_reason": "mechanical_issues_changed",
                "stale_since": "2025-01-01T00:00:00+00:00",
            }
        }

        saved: list[dict] = []
        monkeypatch.setattr(
            post_scan_mod,
            "resolve_plan_load_status",
            lambda _path=None: PlanLoadStatus(plan=plan, degraded=False),
        )
        monkeypatch.setattr(post_scan_mod, "save_state", lambda state, _path=None, **_kwargs: saved.append(state["plan"]))

        reconcile_mod.reconcile_plan_post_scan(_runtime(state=state, force_rescan=True))

        assert len(saved) == 1
        assert "subjective::design_coherence" not in saved[0]["queue_order"]
        assert "subjective_defer_meta" not in saved[0]
        served_ids = {
            item["id"]
            for item in build_work_queue(
                state,
                options=QueueBuildOptions(
                    count=None, include_subjective=True, plan=saved[0]
                ),
            )["items"]
        }
        assert "subjective_review::.::design_coherence" in served_ids

    def test_superseded_issue_removed_from_clusters(self, monkeypatch):
        plan = empty_plan()
        plan["queue_order"] = ["issue-1", "issue-2"]
        plan["clusters"] = {
            "my-cluster": {
                "name": "my-cluster",
                "issue_ids": ["issue-1", "issue-2"],
            }
        }
        state = _make_state(issues={
            "issue-2": _make_issue(status="open"),
        })

        saved: list[dict] = []
        monkeypatch.setattr(
            post_scan_mod,
            "resolve_plan_load_status",
            lambda _path=None: PlanLoadStatus(plan=plan, degraded=False),
        )
        monkeypatch.setattr(post_scan_mod, "save_state", lambda state, _path=None, **_kwargs: saved.append(state["plan"]))

        reconcile_mod.reconcile_plan_post_scan(_runtime(state=state))

        assert len(saved) == 1
        cluster = saved[0]["clusters"]["my-cluster"]
        assert "issue-1" not in cluster["issue_ids"]
        assert "issue-2" in cluster["issue_ids"]

    def test_superseded_issue_removed_from_skipped(self, monkeypatch):
        plan = empty_plan()
        plan["queue_order"] = []
        plan["skipped"] = {
            "issue-1": {
                "issue_id": "issue-1", "kind": "temporary",
                "skipped_at_scan": 1, "review_after": 5,
            },
        }
        state = _make_state(issues={})

        saved: list[dict] = []
        monkeypatch.setattr(
            post_scan_mod,
            "resolve_plan_load_status",
            lambda _path=None: PlanLoadStatus(plan=plan, degraded=False),
        )
        monkeypatch.setattr(post_scan_mod, "save_state", lambda state, _path=None, **_kwargs: saved.append(state["plan"]))

        reconcile_mod.reconcile_plan_post_scan(_runtime(state=state))

        assert len(saved) == 1
        assert "issue-1" not in saved[0]["skipped"]
        assert "issue-1" in saved[0]["superseded"]

    def test_multiple_dirty_steps_save_once(self, monkeypatch):
        """Even when multiple reconciliation steps produce changes, save happens once."""
        plan = empty_plan()
        plan["queue_order"] = ["issue-1"]
        plan["overrides"] = {"issue-1": {"issue_id": "issue-1"}}
        state = _make_state(
            issues={},
            strict_score=85.0, overall_score=90.0,
            objective_score=88.0, verified_strict_score=80.0,
        )

        saved: list[dict] = []
        monkeypatch.setattr(
            post_scan_mod,
            "resolve_plan_load_status",
            lambda _path=None: PlanLoadStatus(plan=plan, degraded=False),
        )
        monkeypatch.setattr(post_scan_mod, "save_state", lambda state, _path=None, **_kwargs: saved.append(state["plan"]))

        reconcile_mod.reconcile_plan_post_scan(_runtime(state=state))

        assert len(saved) == 1
        assert "issue-1" in saved[0]["superseded"]
        # Supersession drained the queue: this IS the boundary scan, so the
        # postflight tick fires in the same scan (post-structural verdict).
        assert (
            saved[0]["refresh_state"].get("postflight_scan_completed_at_scan_count")
            == 1
        )

    def test_plan_path_derived_from_state_path(self, monkeypatch, tmp_path: Path):
        plan = empty_plan()
        state = _make_state()

        loaded_paths: list = []
        saved_paths: list = []

        def mock_load(path=None):
            loaded_paths.append(path)
            return plan

        def mock_save(state, path=None):
            saved_paths.append(path)

        monkeypatch.setattr(
            post_scan_mod,
            "resolve_plan_load_status",
            lambda path=None: PlanLoadStatus(
                plan=mock_load(path), degraded=False
            ),
        )
        monkeypatch.setattr(post_scan_mod, "save_state", mock_save)

        state_dir = tmp_path / ".amussis"
        rt = SimpleNamespace(
            state=state,
            state_path=state_dir / "state-python.json",
            config={},
        )
        reconcile_mod.reconcile_plan_post_scan(rt)

        assert loaded_paths[0] == state_dir / "state-python.json"
        assert loaded_paths[0].parent == rt.state_path.parent

    def test_plan_path_none_when_state_path_none(self, monkeypatch):
        plan = empty_plan()
        state = _make_state()

        loaded_paths: list = []

        def mock_load(path=None):
            loaded_paths.append(path)
            return plan

        monkeypatch.setattr(
            post_scan_mod,
            "resolve_plan_load_status",
            lambda path=None: PlanLoadStatus(
                plan=mock_load(path), degraded=False
            ),
        )
        monkeypatch.setattr(post_scan_mod, "save_state", lambda state, _path=None, **_kwargs: None)

        rt = SimpleNamespace(state=state, state_path=None, config={})
        reconcile_mod.reconcile_plan_post_scan(rt)
        assert loaded_paths[0] is None

    def test_execution_log_records_reconcile(self, monkeypatch):
        plan = empty_plan()
        plan["queue_order"] = ["issue-1"]
        plan["overrides"] = {"issue-1": {"issue_id": "issue-1"}}
        state = _make_state(issues={})

        saved: list[dict] = []
        monkeypatch.setattr(
            post_scan_mod,
            "resolve_plan_load_status",
            lambda _path=None: PlanLoadStatus(plan=plan, degraded=False),
        )
        monkeypatch.setattr(post_scan_mod, "save_state", lambda state, _path=None, **_kwargs: saved.append(state["plan"]))

        reconcile_mod.reconcile_plan_post_scan(_runtime(state=state))

        assert len(saved) == 1
        actions = [e["action"] for e in saved[0].get("execution_log", [])]
        assert "reconcile" in actions

    def test_multiple_issues_superseded_at_once(self, monkeypatch):
        """When several queued issues disappear, all are superseded."""
        plan = empty_plan()
        plan["queue_order"] = ["a", "b", "c"]
        plan["overrides"] = {
            "a": {"issue_id": "a"},
            "b": {"issue_id": "b"},
            "c": {"issue_id": "c"},
        }
        state = _make_state(issues={
            "c": _make_issue(status="open"),
        })

        saved: list[dict] = []
        monkeypatch.setattr(
            post_scan_mod,
            "resolve_plan_load_status",
            lambda _path=None: PlanLoadStatus(plan=plan, degraded=False),
        )
        monkeypatch.setattr(post_scan_mod, "save_state", lambda state, _path=None, **_kwargs: saved.append(state["plan"]))

        reconcile_mod.reconcile_plan_post_scan(_runtime(state=state))

        assert len(saved) == 1
        assert "a" in saved[0]["superseded"]
        assert "b" in saved[0]["superseded"]
        assert "a" not in saved[0]["queue_order"]
        assert "b" not in saved[0]["queue_order"]
        assert "c" in saved[0]["queue_order"]

    def test_save_plan_type_error_is_surfaced_as_warning(self, monkeypatch):
        """``json.dumps`` escaping ``save_plan`` as TypeError is caught, not fatal.

        The scan's own state was already persisted, so a plan-write failure must
        not raise away the whole report; it is surfaced as a stderr warning.
        """
        plan = empty_plan()
        plan["queue_order"] = ["issue-1"]
        plan["overrides"] = {"issue-1": {"issue_id": "issue-1"}}
        state = _make_state(issues={"issue-1": _make_issue(status="resolved")})

        warnings: list[str] = []
        monkeypatch.setattr(
            post_scan_mod,
            "resolve_plan_load_status",
            lambda _path=None: PlanLoadStatus(plan=plan, degraded=False),
        )
        monkeypatch.setattr(
            post_scan_mod,
            "save_state",
            lambda state, _path=None, **_kwargs: (_ for _ in ()).throw(TypeError("not serialisable")),
        )
        monkeypatch.setattr(post_scan_mod, "emit_warning", warnings.append)

        reconcile_mod.reconcile_plan_post_scan(_runtime(state=state))

        assert any("could not be saved" in message for message in warnings)

    def test_save_failure_suppresses_display_and_progression(
        self, monkeypatch, tmp_path: Path
    ):
        """A failed plan write must not announce a completed scan.

        The display claims and every plan-state progression event are gated on
        the save, so a refused write leaves no user-visible or logged claim that
        the plan received the reconciliation.
        """
        progression_file = tmp_path / "progression.jsonl"
        plan = empty_plan()
        state = _make_state()

        monkeypatch.setattr(
            post_scan_mod,
            "resolve_plan_load_status",
            lambda _path=None: PlanLoadStatus(plan=plan, degraded=False),
        )
        monkeypatch.setattr(
            post_scan_mod,
            "save_state",
            lambda state, _path=None, **_kwargs: (_ for _ in ()).throw(ValueError("invalid plan")),
        )
        monkeypatch.setattr(
            reconcile_mod, "_sync_plan_start_scores_and_log", lambda *_a, **_k: True
        )
        monkeypatch.setattr(
            post_scan_mod, "apply_plan_reconciliation", lambda **_k: (False, 0)
        )
        monkeypatch.setattr(
            reconcile_mod,
            "_sync_postflight_scan_completion_and_log",
            lambda *_a, **_k: True,
        )
        monkeypatch.setattr(
            post_scan_mod,
            "reconcile_plan",
            lambda *_a, **_k: reconcile_mod.ReconcileResult(),
        )
        monkeypatch.setattr(
            reconcile_mod,
            "_display_reconcile_results",
            lambda *_a, **_k: (_ for _ in ()).throw(
                AssertionError("display must be gated on the save")
            ),
        )
        monkeypatch.setattr(post_scan_mod, "emit_warning", lambda *_a, **_k: None)
        monkeypatch.setattr(
            "amussis.engine._state.progression_io.progression_path",
            lambda: progression_file,
        )

        reconcile_mod.reconcile_plan_post_scan(_runtime(state=state))

        assert not progression_file.exists()

    def test_postflight_progression_appended_after_successful_save(
        self, monkeypatch, tmp_path: Path
    ):
        """The postflight progression event follows a successful save."""
        progression_file = tmp_path / "progression.jsonl"
        plan = empty_plan()
        state = _make_state(scan_count=7)

        monkeypatch.setattr(
            post_scan_mod,
            "resolve_plan_load_status",
            lambda _path=None: PlanLoadStatus(plan=plan, degraded=False),
        )
        monkeypatch.setattr(post_scan_mod, "save_state", lambda state, _path=None, **_kwargs: None)
        monkeypatch.setattr(
            reconcile_mod, "_sync_plan_start_scores_and_log", lambda *_a, **_k: False
        )
        monkeypatch.setattr(
            post_scan_mod, "apply_plan_reconciliation", lambda **_k: (False, 0)
        )
        monkeypatch.setattr(
            "amussis.app.commands.helpers.queue_progress.plan_aware_queue_breakdown",
            lambda s, p: QueueBreakdown(queue_total=2, subjective=2),
        )
        monkeypatch.setattr(
            "amussis.engine._state.progression_io.progression_path",
            lambda: progression_file,
        )

        reconcile_mod.reconcile_plan_post_scan(_runtime(state=state))

        events = load_progression(progression_file)
        assert any(e["event_type"] == "postflight_scan_completed" for e in events)
        events = load_progression(progression_file)
        assert any(e["event_type"] == "postflight_scan_completed" for e in events)


class TestBoundaryDeferral:
    """Rescan-anytime: mid-queue plain scans defer every lifecycle tick."""

    def _write_plan(self, tmp_path: Path, plan: dict) -> None:
        save_plan(plan, tmp_path / "state.json")

    def _read_plan(self, tmp_path: Path) -> dict:
        return load_plan(tmp_path / "state.json")

    def _state_with_scores(self, *, scan_count: int = 1) -> dict:
        state = _assessed_state()
        state["scan_count"] = scan_count
        state["strict_score"] = 85.0
        state["overall_score"] = 90.0
        state["objective_score"] = 88.0
        state["verified_strict_score"] = 80.0
        return state

    def _runtime_obj(self, tmp_path: Path, state: dict, *, force_rescan: bool = False):
        return SimpleNamespace(
            state=state,
            state_path=tmp_path / "state.json",
            config={},
            force_rescan=force_rescan,
        )

    def _stub_progression(self, monkeypatch, tmp_path: Path) -> Path:
        progressive = tmp_path / "progression.jsonl"
        monkeypatch.setattr(
            "amussis.engine._state.progression_io.progression_path",
            lambda: progressive,
        )
        return progressive

    def test_mid_queue_scan_defers_plan_start_consumption_and_seeding(
        self, tmp_path, monkeypatch
    ):
        plan = _plan_with_start_scores()
        self._write_plan(tmp_path, plan)
        state = self._state_with_scores()
        # Queued item alive in state: the queue stays mid-cycle after
        # structural reconciliation, so the verdict defers the ticks.
        state["work_items"] = {
            "orphaned::mod.py::helper": _make_issue(status="open")
        }
        monkeypatch.setattr(
            "amussis.app.commands.scan.plan_reconcile.append_progression_event",
            lambda *a, **k: None,
        )

        reconcile_mod.reconcile_plan_post_scan(self._runtime_obj(tmp_path, state))

        saved = self._read_plan(tmp_path)
        assert saved["plan_start_scores"] == {
            "strict": 70.0,
            "overall": 75.0,
            "objective": 72.0,
            "verified": 68.0,
        }

    def test_mid_queue_scan_absent_baseline_stays_absent_and_no_ticks(
        self, tmp_path, monkeypatch
    ):
        plan = empty_plan()
        plan["queue_order"] = ["orphaned::mod.py::helper"]
        self._write_plan(tmp_path, plan)
        state = self._state_with_scores()
        state["work_items"] = {
            "orphaned::mod.py::helper": _make_issue(status="open")
        }
        monkeypatch.setattr(
            "amussis.app.commands.scan.plan_reconcile.append_progression_event",
            lambda *a, **k: None,
        )

        reconcile_mod.reconcile_plan_post_scan(self._runtime_obj(tmp_path, state))

        saved = self._read_plan(tmp_path)
        assert saved["plan_start_scores"] == {}
        actions = [entry.get("action") for entry in saved.get("execution_log", [])]
        assert "seed_start_scores" not in actions
        assert "clear_start_scores" not in actions
        assert "complete_postflight_scan" not in actions

    def test_queue_empty_scan_seeds_baseline_and_marks_postflight(
        self, tmp_path, monkeypatch
    ):
        plan = empty_plan()
        plan["queue_order"] = ["workflow::run-scan"]
        self._write_plan(tmp_path, plan)
        state = self._state_with_scores()
        monkeypatch.setattr(
            "amussis.app.commands.scan.plan_reconcile.append_progression_event",
            lambda *a, **k: None,
        )

        reconcile_mod.reconcile_plan_post_scan(self._runtime_obj(tmp_path, state))

        saved = self._read_plan(tmp_path)
        assert saved["plan_start_scores"]["strict"] == 85.0
        assert (
            saved["refresh_state"]["postflight_scan_completed_at_scan_count"]
            == lifecycle_scan_count(state)
        )

    def test_force_rescan_fires_boundary_and_resets_baseline(
        self, tmp_path, monkeypatch
    ):
        plan = _plan_with_start_scores()
        plan["scan_count_at_plan_start"] = 0
        self._write_plan(tmp_path, plan)
        state = self._state_with_scores(scan_count=3)
        monkeypatch.setattr(
            "amussis.app.commands.scan.plan_reconcile.append_progression_event",
            lambda *a, **k: None,
        )

        reconcile_mod.reconcile_plan_post_scan(
            self._runtime_obj(tmp_path, state, force_rescan=True)
        )

        saved = self._read_plan(tmp_path)
        assert saved["plan_start_scores"]["strict"] == 85.0
        assert saved["scan_count_at_plan_start"] == 3

    def test_mid_queue_scan_defers_plan_start_and_postflight_with_folded_count(
        self, tmp_path, monkeypatch
    ):
        plan = _plan_with_start_scores()
        plan["scan_count_at_plan_start"] = 1
        self._write_plan(tmp_path, plan)
        state = self._state_with_scores(scan_count=2)
        state["scan_metadata"] = {
            "source": "scan",
            "deferred_scans_since_boundary": 1,
        }
        state["work_items"] = {
            "orphaned::mod.py::helper": _make_issue(status="open")
        }
        assert lifecycle_scan_count(state) == 1
        assert scan_gate_status(plan, lifecycle_scan_count(state)) == (False, 1, 1)
        monkeypatch.setattr(
            "amussis.app.commands.scan.plan_reconcile.append_progression_event",
            lambda *a, **k: None,
        )

        reconcile_mod.reconcile_plan_post_scan(self._runtime_obj(tmp_path, state))

        saved = self._read_plan(tmp_path)
        assert saved["plan_start_scores"]["strict"] == 70.0
        assert (
            scan_gate_status(saved, lifecycle_scan_count(state)) == (False, 1, 1)
        )
        assert (
            saved["refresh_state"].get("postflight_scan_completed_at_scan_count")
            is None
        )

    def test_mid_queue_scan_via_merge_expires_provisional(
        self, tmp_path, monkeypatch
    ):
        # Migrated: this pinned the defective boundary-only expiry —
        # a never-empty queue made provisional credit permanent. Expiry is
        # integrity, so a deferred scan still expires it; the lifecycle
        # scan_count fold (asserted below) is unchanged.
        state = _assessed_state()
        state["subjective_assessments"]["design_coherence"] = {
            "score": 90.0,
            "source": "manual_override",
            "assessed_at": "2026-01-01T00:00:00Z",
            "provisional_override": True,
            "provisional_until_scan": 2,
        }
        # Pre-merge count 1: this scan is index 2, so the stamp is due.
        state["scan_count"] = 0
        state["scan_metadata"] = {
            "python": {
                "scan_path": ".",
                "last_scan": "2026-01-01T00:00:00Z",
                "scan_count": 1,
                "deferred_scans_since_boundary": 0,
                "last_deferred_scan": None,
            },
        }
        # Served queued work keeps this a mid-queue scan for the peek.
        state["work_items"] = {
            "orphaned::mod.py::helper": _make_issue(status="open")
        }
        plan = _plan_with_work()
        self._write_plan(tmp_path, plan)
        runtime = _boundary_runtime(tmp_path, state)
        _stub_merge_io(monkeypatch, runtime)
        monkeypatch.setattr(
            workflow_reporting, "_reconcile_plan_post_scan", lambda rt, **kwargs: None
        )

        merge_scan_results(runtime, [], {}, None)

        payload = runtime.state["subjective_assessments"]["design_coherence"]
        assert runtime.deferred_scan is True
        assert payload["score"] == 0.0
        assert "provisional_until_scan" not in payload
        assert runtime.expired_provisional_keys == ["design_coherence"]
        lifecycle, deferred = _lifecycle_counts(runtime.state)
        assert lifecycle == 1
        assert deferred == 1

    def test_queue_empty_scan_via_merge_expires_provisional(self, tmp_path, monkeypatch):
        state = _assessed_state()
        state["subjective_assessments"]["design_coherence"] = {
            "score": 90.0,
            "source": "manual_override",
            "assessed_at": "2026-01-01T00:00:00Z",
            "provisional_override": True,
            "provisional_until_scan": 2,
        }
        plan = empty_plan()
        plan["queue_order"] = ["workflow::run-scan"]
        self._write_plan(tmp_path, plan)
        state["scan_metadata"] = {
            "source": "scan",
            "python": {
                "scan_path": ".",
                "last_scan": "2026-01-01T00:00:00Z",
                "scan_count": 1,
                "deferred_scans_since_boundary": 0,
                "last_deferred_scan": None,
            },
        }
        state["scan_count"] = 0
        runtime = _boundary_runtime(tmp_path, state)
        _stub_merge_io(monkeypatch, runtime)
        monkeypatch.setattr(
            workflow_reporting, "_reconcile_plan_post_scan", lambda rt, **kwargs: None
        )

        merge_scan_results(runtime, [], {}, None)

        payload = runtime.state["subjective_assessments"]["design_coherence"]
        assert payload["score"] == 0.0
        assert runtime.expired_provisional_keys == ["design_coherence"]
        lifecycle, deferred = _lifecycle_counts(runtime.state)
        assert lifecycle == 2
        assert deferred == 0

    def test_force_rescan_via_merge_expires_provisional(self, tmp_path, monkeypatch):
        state = _assessed_state()
        state["subjective_assessments"]["design_coherence"] = {
            "score": 90.0,
            "source": "manual_override",
            "assessed_at": "2026-01-01T00:00:00Z",
            "provisional_override": True,
            "provisional_until_scan": 2,
        }
        plan = _plan_with_work()
        self._write_plan(tmp_path, plan)
        state["scan_metadata"] = {
            "source": "scan",
            "python": {
                "scan_path": ".",
                "last_scan": "2026-01-01T00:00:00Z",
                "scan_count": 1,
                "deferred_scans_since_boundary": 0,
                "last_deferred_scan": None,
            },
        }
        state["scan_count"] = 0
        runtime = _boundary_runtime(tmp_path, state, force_rescan=True)
        _stub_merge_io(monkeypatch, runtime)
        monkeypatch.setattr(
            workflow_reporting, "_reconcile_plan_post_scan", lambda rt, **kwargs: None
        )

        merge_scan_results(runtime, [], {}, None)

        payload = runtime.state["subjective_assessments"]["design_coherence"]
        assert payload["score"] == 0.0
        assert runtime.expired_provisional_keys == ["design_coherence"]

    def test_malformed_provisional_stamp_fails_closed(self):
        # A present-but-malformed provisional_until_scan (non-int, bool, or
        # zero) must expire, never exempt: the old guard skipped every
        # non-int stamp forever. A payload with no stamp and no provisional
        # flag is an ordinary assessment and must survive untouched.
        state = _assessed_state()
        state["scan_metadata"] = {
            "python": {"scan_count": 1, "scan_path": ".", "last_scan": "2026-01-01T00:00:00Z"}
        }

        def _provisional(stamp: object) -> dict:
            return {
                "score": 90.0,
                "source": "manual_override",
                "assessed_at": "2026-01-01T00:00:00Z",
                "provisional_override": True,
                "provisional_until_scan": stamp,
            }

        state["subjective_assessments"] = {
            "string_stamp": _provisional("2"),
            "none_stamp": _provisional(None),
            "float_stamp": _provisional(2.0),
            "bool_stamp": _provisional(True),
            "zero_stamp": _provisional(0),
            "flag_without_stamp": {
                "score": 90.0,
                "source": "manual_override",
                "assessed_at": "2026-01-01T00:00:00Z",
                "provisional_override": True,
            },
            "future_stamp": _provisional(99),
            "plain": {
                "score": 80.0,
                "source": "holistic",
                "assessed_at": "2026-01-01T00:00:00Z",
            },
        }

        expired = workflow_reporting._expire_provisional_overrides(
            state, now="2026-01-02T00:00:00Z"
        )

        assert expired == [
            "bool_stamp",
            "flag_without_stamp",
            "float_stamp",
            "none_stamp",
            "string_stamp",
            "zero_stamp",
        ]
        for key in expired:
            payload = state["subjective_assessments"][key]
            assert payload["score"] == 0.0
            assert "provisional_until_scan" not in payload
        assert state["subjective_assessments"]["future_stamp"]["score"] == 90.0
        assert state["subjective_assessments"]["plain"]["score"] == 80.0

    def test_mid_queue_scan_still_runs_structural_reconciliation(
        self, tmp_path, monkeypatch
    ):
        plan = empty_plan()
        plan["queue_order"] = ["orphaned::mod.py::gone"]
        plan["plan_start_scores"] = {
            "strict": 70.0,
            "overall": 75.0,
            "objective": 72.0,
            "verified": 68.0,
        }
        self._write_plan(tmp_path, plan)
        state = _assessed_state()
        state["work_items"] = {}
        monkeypatch.setattr(
            "amussis.app.commands.scan.plan_reconcile.append_progression_event",
            lambda *a, **k: None,
        )

        reconcile_mod.reconcile_plan_post_scan(self._runtime_obj(tmp_path, state))

        saved = self._read_plan(tmp_path)
        assert "orphaned::mod.py::gone" not in saved["queue_order"]
        assert "orphaned::mod.py::gone" in json.dumps(saved)

    def test_force_rescan_carry_forward_stamps_folded_dialect(
        self, tmp_path, monkeypatch
    ):
        """The promoted marker speaks folded dialect, never the raw count."""
        plan = empty_plan()
        plan["queue_order"] = ["workflow::run-scan"]
        plan["plan_start_scores"] = {
            "strict": 50.0,
            "overall": 51.0,
            "objective": 52.0,
            "verified": 53.0,
        }
        plan["refresh_state"] = {
            "lifecycle_phase": "plan",
            "postflight_scan_completed_at_scan_count": 5,
            "subjective_review_completed_at_scan_count": 5,
        }
        self._write_plan(tmp_path, plan)
        state = self._state_with_scores(scan_count=8)
        # Two deferred scans folded out: lifecycle count is 6, raw is 8.
        state["scan_metadata"] = {
            "source": "scan",
            "deferred_scans_since_boundary": 2,
        }
        monkeypatch.setattr(
            "amussis.app.commands.scan.plan_reconcile.append_progression_event",
            lambda *a, **k: None,
        )

        reconcile_mod.reconcile_plan_post_scan(
            self._runtime_obj(tmp_path, state, force_rescan=True)
        )

        saved = self._read_plan(tmp_path)
        assert saved["refresh_state"]["subjective_review_completed_at_scan_count"] == 6
        assert (
            saved["refresh_state"]["postflight_scan_completed_at_scan_count"] == 6
        )

    def test_real_runtime_without_peek_defers_ticks_mid_queue(
        self, tmp_path, monkeypatch
    ):
        """A real ScanRuntime never peeked must not force the boundary.

        ``deferred_scan`` defaults to ``None`` (no verdict yet), so the
        engine recomputes from the loaded plan instead of receiving a
        fabricated boundary hint. The queued item is alive in state, so
        the post-structural verdict stays mid-queue (deferred).
        """
        plan = _plan_with_work()
        self._write_plan(tmp_path, plan)
        state = self._state_with_scores(scan_count=2)
        state["work_items"] = {
            "orphaned::mod.py::helper": _make_issue(status="open")
        }
        state["scan_metadata"] = {
            "source": "scan",
            "deferred_scans_since_boundary": 1,
        }
        runtime = _boundary_runtime(tmp_path, state)
        assert runtime.deferred_scan is None
        monkeypatch.setattr(
            "amussis.app.commands.scan.plan_reconcile.append_progression_event",
            lambda *a, **k: None,
        )

        reconcile_mod.reconcile_plan_post_scan(runtime)

        saved = self._read_plan(tmp_path)
        assert saved["plan_start_scores"]["strict"] == 70.0
        assert (
            saved["refresh_state"].get("postflight_scan_completed_at_scan_count")
            is None
        )

    def test_peek_deferred_drain_flips_to_boundary_and_corrects_stamps(
        self, tmp_path, monkeypatch
    ):
        """Supersession drains the queue: post-structural truth is boundary.

        The peek predicted deferred, so the merge folded this scan out;
        the verdict flip must correct the stamps (counter cleared,
        ``last_scan`` advanced) in the same transaction.
        """
        plan = _plan_with_work()
        self._write_plan(tmp_path, plan)
        state = _assessed_state()
        state["scan_metadata"] = {
            "source": "scan",
            "python": {
                "scan_path": ".",
                "last_scan": "2026-01-01T00:00:00Z",
                "scan_count": 1,
                "deferred_scans_since_boundary": 0,
                "last_deferred_scan": None,
            },
        }
        # Zeroed: fold_v4 mints an unknown entry from top scalars on merge;
        # count 0 keeps it sum-neutral for the lifecycle fold.
        state["scan_count"] = 0
        runtime = _boundary_runtime(tmp_path, state)
        _stub_merge_io(monkeypatch, runtime)
        monkeypatch.setattr(
            "amussis.app.commands.scan.plan_reconcile.append_progression_event",
            lambda *a, **k: None,
        )

        merge_scan_results(runtime, [], {}, None)

        saved = self._read_plan(tmp_path)
        entry = _lang_entry(runtime.state)
        assert saved["queue_order"] == []
        assert saved["plan_start_scores"] == {}
        assert entry["deferred_scans_since_boundary"] == 0
        assert entry["last_deferred_scan"] is None
        assert entry["last_scan"] != "2026-01-01T00:00:00Z"
        history_ts = (runtime.state.get("scan_history") or [])[-1]["timestamp"]
        assert entry["last_scan"] == history_ts
        assert lifecycle_scan_count(runtime.state) == entry["scan_count"]

    def test_peek_boundary_resurface_flips_to_deferred_and_corrects_stamps(
        self, tmp_path, monkeypatch
    ):
        """Resurfacing refills the queue: truth is deferred, ticks stay off.

        The peek predicted boundary, so the merge cleared the fold and
        advanced ``last_scan``; the flip must restore the pre-scan stamps.
        """
        plan = empty_plan()
        plan["queue_order"] = []
        plan["plan_start_scores"] = {
            "strict": 70.0,
            "overall": 75.0,
            "objective": 72.0,
            "verified": 68.0,
        }
        plan["skipped"] = {
            "issue-1": {
                "issue_id": "issue-1",
                "kind": "temporary",
                "reason": None,
                "note": None,
                "attestation": None,
                "created_at": "2026-01-01T00:00:00Z",
                "review_after": 2,
                "skipped_at_scan": 0,
            }
        }
        self._write_plan(tmp_path, plan)
        state = _make_state(scan_count=1)
        state["issues"] = {"issue-1": _make_issue(status="open")}
        prev_meta = {
            "source": "scan",
            "python": {
                "scan_path": ".",
                "last_scan": "2026-01-01T00:00:00Z",
                "scan_count": 1,
                "deferred_scans_since_boundary": 1,
                "last_deferred_scan": "2025-12-15T00:00:00Z",
            },
            "last_measurement_scan": "2025-12-01T00:00:00Z",
            "measure_only_scans_since_baseline": 1,
        }
        state["scan_metadata"] = json.loads(json.dumps(prev_meta))
        runtime = _boundary_runtime(tmp_path, state)
        runtime.state_baseline = {"scan_metadata": json.loads(json.dumps(prev_meta))}
        _stub_merge_io(monkeypatch, runtime)
        monkeypatch.setattr(
            "amussis.app.commands.scan.plan_reconcile.append_progression_event",
            lambda *a, **k: None,
        )

        merge_scan_results(runtime, [], {}, None)

        saved = self._read_plan(tmp_path)
        entry = _lang_entry(runtime.state)
        meta = runtime.state["scan_metadata"]
        assert "issue-1" in saved["queue_order"]
        assert (
            saved["refresh_state"].get("postflight_scan_completed_at_scan_count")
            is None
        )
        assert entry["last_scan"] == "2026-01-01T00:00:00Z"
        assert entry["deferred_scans_since_boundary"] == 2
        assert entry["last_deferred_scan"] == runtime.state["scan_history"][-1][
            "timestamp"
        ]
        assert meta["measure_only_scans_since_baseline"] == 1
        assert meta["last_measurement_scan"] == "2025-12-01T00:00:00Z"

    def test_drain_flip_absorbs_unknown_bucket_only(self, tmp_path, monkeypatch):
        """Correction mirrors the writer's unknown absorb on a drain flip.

        The peeked-deferred merge left the unknown bucket's deferred
        counter at its pre-scan value; truth is boundary, so the
        correction absorbs it (deferred only) while a live other-lang
        entry keeps its own pending counter untouched.
        """
        plan = _plan_with_work()
        self._write_plan(tmp_path, plan)
        state = _assessed_state()
        state.pop("scan_count", None)
        state.pop("last_scan", None)
        state["scan_metadata"] = {
            "source": "scan",
            "python": {
                "scan_path": ".",
                "last_scan": "2026-01-01T00:00:00Z",
                "scan_count": 1,
                "deferred_scans_since_boundary": 0,
                "last_deferred_scan": None,
            },
            "unknown": {
                "scan_path": ".",
                "last_scan": "2025-12-15T00:00:00Z",
                "scan_count": 3,
                "deferred_scans_since_boundary": 1,
                "last_deferred_scan": "2025-12-15T00:00:00Z",
            },
            "rust": {
                "scan_path": ".",
                "last_scan": "2026-01-01T00:00:00Z",
                "scan_count": 2,
                "deferred_scans_since_boundary": 1,
                "last_deferred_scan": "2025-12-20T00:00:00Z",
            },
        }
        runtime = _boundary_runtime(tmp_path, state)
        _stub_merge_io(monkeypatch, runtime)
        monkeypatch.setattr(
            "amussis.app.commands.scan.plan_reconcile.append_progression_event",
            lambda *a, **k: None,
        )

        merge_scan_results(runtime, [], {}, None)

        assert self._read_plan(tmp_path)["plan_start_scores"] == {}
        unknown = _lang_entry(runtime.state, "unknown")
        assert unknown["deferred_scans_since_boundary"] == 0
        assert unknown["last_deferred_scan"] == "2025-12-15T00:00:00Z"
        assert _lang_entry(runtime.state, "rust")["deferred_scans_since_boundary"] == 1
        assert lifecycle_scan_count(runtime.state) == 6

    def test_resurface_flip_restores_unknown_bucket(self, tmp_path, monkeypatch):
        """Correction un-absorbs the unknown bucket on a resurface flip.

        The peeked-boundary merge absorbed the unknown bucket; truth is
        deferred, so the correction restores its pre-scan deferred count
        from the baseline while a live other-lang entry stays untouched.
        """
        plan = empty_plan()
        plan["queue_order"] = []
        plan["plan_start_scores"] = {
            "strict": 70.0,
            "overall": 75.0,
            "objective": 72.0,
            "verified": 68.0,
        }
        plan["skipped"] = {
            "issue-1": {
                "issue_id": "issue-1",
                "kind": "temporary",
                "reason": None,
                "note": None,
                "attestation": None,
                "created_at": "2026-01-01T00:00:00Z",
                "review_after": 2,
                "skipped_at_scan": 0,
            }
        }
        self._write_plan(tmp_path, plan)
        state = _assessed_state()
        state.pop("scan_count", None)
        state.pop("last_scan", None)
        state["work_items"] = {"issue-1": _make_issue(status="open")}
        prev_meta = {
            "source": "scan",
            "python": {
                "scan_path": ".",
                "last_scan": "2026-01-01T00:00:00Z",
                "scan_count": 1,
                "deferred_scans_since_boundary": 1,
                "last_deferred_scan": "2025-12-15T00:00:00Z",
            },
            "unknown": {
                "scan_path": ".",
                "last_scan": "2025-12-15T00:00:00Z",
                "scan_count": 3,
                "deferred_scans_since_boundary": 1,
                "last_deferred_scan": "2025-12-15T00:00:00Z",
            },
            "rust": {
                "scan_path": ".",
                "last_scan": "2026-01-01T00:00:00Z",
                "scan_count": 2,
                "deferred_scans_since_boundary": 1,
                "last_deferred_scan": "2025-12-20T00:00:00Z",
            },
            "last_measurement_scan": "2025-12-01T00:00:00Z",
            "measure_only_scans_since_baseline": 1,
        }
        state["scan_metadata"] = json.loads(json.dumps(prev_meta))
        runtime = _boundary_runtime(tmp_path, state)
        runtime.state_baseline = {"scan_metadata": json.loads(json.dumps(prev_meta))}
        _stub_merge_io(monkeypatch, runtime)
        monkeypatch.setattr(
            "amussis.app.commands.scan.plan_reconcile.append_progression_event",
            lambda *a, **k: None,
        )

        merge_scan_results(runtime, [], {}, None)

        saved = self._read_plan(tmp_path)
        assert "issue-1" in saved["queue_order"]
        unknown = _lang_entry(runtime.state, "unknown")
        assert unknown["deferred_scans_since_boundary"] == 1
        assert _lang_entry(runtime.state, "rust")["deferred_scans_since_boundary"] == 1
        assert lifecycle_scan_count(runtime.state) == 2

    def test_drain_flip_stamps_governing_profile_and_declared_set(
        self, tmp_path, monkeypatch
    ):
        """Peek-deferred merge withheld the boundary stamps; correction writes them.

        The drain flip means this scan *is* the boundary, so the profile
        and declared detector set it carries (objective profile, empty
        declared set from the fake language) must replace the predecessor
        boundary's full/old_det stamps, not leave them governing.
        """
        plan = _plan_with_work()
        self._write_plan(tmp_path, plan)
        state = _assessed_state()
        state.pop("scan_count", None)
        state.pop("last_scan", None)
        state["scan_metadata"] = {
            "source": "scan",
            "python": {
                "scan_path": ".",
                "last_scan": "2026-01-01T00:00:00Z",
                "scan_count": 1,
                "deferred_scans_since_boundary": 0,
                "last_deferred_scan": None,
                "scan_profile": "full",
                "declared_detectors": ["old_det"],
            },
        }
        runtime = _boundary_runtime(tmp_path, state)
        runtime.profile = "objective"
        _stub_merge_io(monkeypatch, runtime)
        monkeypatch.setattr(
            "amussis.app.commands.scan.plan_reconcile.append_progression_event",
            lambda *a, **k: None,
        )

        merge_scan_results(runtime, [], {}, None)

        entry = _lang_entry(runtime.state)
        assert entry["deferred_scans_since_boundary"] == 0
        assert entry["scan_profile"] == "objective"
        assert entry["declared_detectors"] == []
        assert scan_profile_of(runtime.state, "python") == "objective"

    def test_resurface_flip_restores_governing_profile_and_declared_set(
        self, tmp_path, monkeypatch
    ):
        """Peek-boundary merge stamped this scan; truth-deferred restores governing stamps.

        The resurface flip means this scan is mid-queue, so the objective
        profile and empty declared set the peeked-boundary merge wrote
        must not govern: the predecessor boundary's full/old_det stamps
        are restored from the baseline snapshot.
        """
        plan = empty_plan()
        plan["queue_order"] = []
        plan["plan_start_scores"] = {
            "strict": 70.0,
            "overall": 75.0,
            "objective": 72.0,
            "verified": 68.0,
        }
        plan["skipped"] = {
            "issue-1": {
                "issue_id": "issue-1",
                "kind": "temporary",
                "reason": None,
                "note": None,
                "attestation": None,
                "created_at": "2026-01-01T00:00:00Z",
                "review_after": 2,
                "skipped_at_scan": 0,
            }
        }
        self._write_plan(tmp_path, plan)
        state = _assessed_state()
        state.pop("scan_count", None)
        state.pop("last_scan", None)
        state["work_items"] = {"issue-1": _make_issue(status="open")}
        prev_meta = {
            "source": "scan",
            "python": {
                "scan_path": ".",
                "last_scan": "2026-01-01T00:00:00Z",
                "scan_count": 1,
                "deferred_scans_since_boundary": 1,
                "last_deferred_scan": "2025-12-15T00:00:00Z",
                "scan_profile": "full",
                "declared_detectors": ["old_det"],
            },
            "last_measurement_scan": "2025-12-01T00:00:00Z",
            "measure_only_scans_since_baseline": 1,
        }
        state["scan_metadata"] = json.loads(json.dumps(prev_meta))
        runtime = _boundary_runtime(tmp_path, state)
        runtime.profile = "objective"
        runtime.state_baseline = {"scan_metadata": json.loads(json.dumps(prev_meta))}
        _stub_merge_io(monkeypatch, runtime)
        monkeypatch.setattr(
            "amussis.app.commands.scan.plan_reconcile.append_progression_event",
            lambda *a, **k: None,
        )

        merge_scan_results(runtime, [], {}, None)

        entry = _lang_entry(runtime.state)
        assert entry["deferred_scans_since_boundary"] == 2
        assert entry["scan_profile"] == "full"
        assert entry["declared_detectors"] == ["old_det"]
        assert scan_profile_of(runtime.state, "python") == "full"

    def test_correction_never_stamps_unknown_bucket_as_scanned_lang(self):
        """Sole-entry fallback must not treat the unknown bucket as python's.

        The writer resolves its own lang independently and would mint a
        python entry; the bucket holds only pre-migration history, so a
        correction whose scanned-lang entry is absent leaves it alone.
        """
        from types import SimpleNamespace

        unknown = {
            "scan_path": ".",
            "last_scan": "2025-12-15T00:00:00Z",
            "scan_count": 3,
            "deferred_scans_since_boundary": 1,
            "last_deferred_scan": "2025-12-15T00:00:00Z",
        }
        runtime = SimpleNamespace(
            state={"scan_metadata": {"source": "scan", "unknown": dict(unknown)}},
            lang=SimpleNamespace(name="python"),
            deferred_scan=False,
            state_baseline={
                "scan_metadata": {"source": "scan", "unknown": dict(unknown)}
            },
        )

        reconcile_mod._correct_deferred_stamps(runtime, boundary_crossed=False)

        assert runtime.deferred_scan is True
        assert _lang_entry(runtime.state, "unknown")["deferred_scans_since_boundary"] == 1

    def test_resurface_flip_restores_legacy_profile_spelling(self):
        """Baseline entries using only the legacy ``profile`` key restore verbatim.

        The peeked-boundary merge stamped ``scan_profile``; on a resurface
        flip the correction must pop it and restore the predecessor's
        ``profile`` spelling (and declared set) so the governing profile
        reads exactly as the baseline wrote it.
        """
        from types import SimpleNamespace

        prev_entry = {
            "scan_path": ".",
            "last_scan": "2026-01-01T00:00:00Z",
            "scan_count": 1,
            "deferred_scans_since_boundary": 1,
            "last_deferred_scan": "2025-12-15T00:00:00Z",
            "profile": "full",
            "declared_detectors": ["old_det"],
        }
        entry = dict(prev_entry)
        entry["scan_profile"] = "objective"
        entry.pop("profile", None)
        entry["declared_detectors"] = []
        entry["last_scan"] = "2026-02-01T00:00:00Z"
        entry["deferred_scans_since_boundary"] = 0
        entry["last_deferred_scan"] = None
        runtime = SimpleNamespace(
            state={"scan_metadata": {"source": "scan", "python": entry}},
            lang=SimpleNamespace(name="python"),
            deferred_scan=False,
            profile="objective",
            declared_detectors=frozenset(),
            state_baseline={
                "scan_metadata": {"source": "scan", "python": dict(prev_entry)}
            },
        )

        reconcile_mod._correct_deferred_stamps(runtime, boundary_crossed=False)

        assert entry.get("profile") == "full"
        assert "scan_profile" not in entry
        assert entry["declared_detectors"] == ["old_det"]
        assert entry["deferred_scans_since_boundary"] == 2
        assert entry["last_scan"] == "2026-01-01T00:00:00Z"
        assert scan_profile_of(runtime.state, "python") == "full"

    def test_drain_flip_corrected_stamps_reach_disk(self, tmp_path, monkeypatch):
        """Unstubbed merge path: corrected stamps persist in state.json."""
        from amussis.engine._state.persistence import load_state, save_state as _save_state

        monkeypatch.chdir(tmp_path)
        plan = _plan_with_work()
        state = self._state_with_scores()
        state["scan_metadata"] = {
            "source": "scan",
            "python": {
                "scan_path": ".",
                "last_scan": "2026-01-01T00:00:00Z",
                "scan_count": 1,
                "deferred_scans_since_boundary": 0,
                "last_deferred_scan": None,
            },
        }
        state["scan_count"] = 0
        _save_state(state, tmp_path / "state.json")
        self._write_plan(tmp_path, plan)
        state["plan"] = plan
        runtime = _boundary_runtime(tmp_path, state)
        monkeypatch.setattr(
            "amussis.app.commands.scan.plan_reconcile.append_progression_event",
            lambda *a, **k: None,
        )

        merge_scan_results(runtime, [], {}, None)

        disk = load_state(tmp_path / "state.json")
        entry = _lang_entry(disk)
        assert entry["deferred_scans_since_boundary"] == 0
        assert entry["last_deferred_scan"] is None
        assert entry["last_scan"] != "2026-01-01T00:00:00Z"
        assert entry["last_scan"] == disk["scan_history"][-1]["timestamp"]
        assert lifecycle_scan_count(disk) == entry["scan_count"]
        assert self._read_plan(tmp_path)["plan_start_scores"] == {}

    def test_resurface_flip_corrected_stamps_reach_disk(
        self, tmp_path, monkeypatch
    ):
        """Unstubbed merge path: restored fold persists in state.json."""
        from amussis.engine._state.persistence import load_state, save_state as _save_state
        from amussis.engine.contracts.issues import make_issue

        monkeypatch.chdir(tmp_path)
        issue = make_issue(
            "test_coverage",
            "src/issue1.py",
            "untested_module",
            tier=3,
            confidence="high",
            summary="Synthetic owner",
            detail={"kind": "untested_module", "loc": 40, "loc_weight": 1.0},
        )
        plan = empty_plan()
        plan["queue_order"] = []
        plan["plan_start_scores"] = {
            "strict": 70.0,
            "overall": 75.0,
            "objective": 72.0,
            "verified": 68.0,
        }
        plan["skipped"] = {
            issue["id"]: {
                "issue_id": issue["id"],
                "kind": "temporary",
                "reason": None,
                "note": None,
                "attestation": None,
                "created_at": "2026-01-01T00:00:00Z",
                "review_after": 2,
                "skipped_at_scan": 0,
            }
        }
        state = _make_state(scan_count=1)
        state["work_items"] = {issue["id"]: issue}
        prev_meta = {
            "source": "scan",
            "python": {
                "scan_path": ".",
                "last_scan": "2026-01-01T00:00:00Z",
                "scan_count": 1,
                "deferred_scans_since_boundary": 1,
                "last_deferred_scan": "2025-12-15T00:00:00Z",
            },
            "last_measurement_scan": "2025-12-01T00:00:00Z",
            "measure_only_scans_since_baseline": 1,
        }
        state["scan_metadata"] = json.loads(json.dumps(prev_meta))
        _save_state(state, tmp_path / "state.json")
        self._write_plan(tmp_path, plan)
        state["plan"] = plan
        runtime = _boundary_runtime(tmp_path, state)
        runtime.state_baseline = {"scan_metadata": json.loads(json.dumps(prev_meta))}
        monkeypatch.setattr(
            "amussis.app.commands.scan.plan_reconcile.append_progression_event",
            lambda *a, **k: None,
        )

        merge_scan_results(runtime, [], {}, None)

        disk = load_state(tmp_path / "state.json")
        entry = _lang_entry(disk)
        meta = disk["scan_metadata"]
        assert entry["last_scan"] == "2026-01-01T00:00:00Z"
        assert entry["deferred_scans_since_boundary"] == 2
        assert entry["last_deferred_scan"] == disk["scan_history"][-1]["timestamp"]
        assert meta["measure_only_scans_since_baseline"] == 1
        assert meta["last_measurement_scan"] == "2025-12-01T00:00:00Z"
        assert issue["id"] in self._read_plan(tmp_path)["queue_order"]

    @pytest.mark.parametrize("initial_scope", [".", None])
    def test_narrowed_scan_stays_deferred_without_boundary_flip(
        self, tmp_path, monkeypatch, initial_scope
    ):
        """A narrowed scan evaluates peek and post-merge on the original scope.

        The queued item lies outside the narrowed scan scope but inside the
        pre-merge scope, so it must remain served: the scan stays deferred and
        post-scan reconcile agrees, with no stamp-correcting flip.
        """
        item_id = "complexity::other/b.py::x"
        issue = _make_issue(status="open")
        issue["id"] = item_id
        issue["file"] = "other/b.py"
        plan = empty_plan()
        plan["queue_order"] = [item_id]
        plan["plan_start_scores"] = {
            "strict": 70.0,
            "overall": 75.0,
            "objective": 72.0,
            "verified": 68.0,
        }
        self._write_plan(tmp_path, plan)
        state = self._state_with_scores(scan_count=1)
        state["work_items"] = {item_id: issue}
        python_entry = {
            "last_scan": "2026-01-01T00:00:00Z",
            "scan_count": 1,
            "deferred_scans_since_boundary": 0,
            "last_deferred_scan": None,
        }
        if initial_scope is not None:
            python_entry["scan_path"] = initial_scope
        state["scan_metadata"] = {"source": "scan", "python": python_entry}
        runtime = _boundary_runtime(tmp_path, state)
        _stub_merge_io(monkeypatch, runtime)
        monkeypatch.setattr(workflow_reporting, "rel", lambda p: "src")
        monkeypatch.setattr(
            "amussis.app.commands.scan.plan_reconcile.append_progression_event",
            lambda *a, **k: None,
        )
        peeked: list[bool] = []
        real_peek = workflow_reporting.peek_scan_deferred

        def _peek(rt, **kwargs):
            value = real_peek(rt, **kwargs)
            peeked.append(value)
            return value

        monkeypatch.setattr(workflow_reporting, "peek_scan_deferred", _peek)
        verdicts: list[tuple[object, bool]] = []
        real_correct = reconcile_mod._correct_deferred_stamps

        def _correct(rt, boundary_crossed):
            verdicts.append((rt.deferred_scan, boundary_crossed))
            return real_correct(rt, boundary_crossed)

        monkeypatch.setattr(reconcile_mod, "_correct_deferred_stamps", _correct)

        merge_scan_results(runtime, [], {}, None)

        assert peeked == [True]
        assert verdicts == [(True, False)]
        assert runtime.deferred_scan is True
        entry = _lang_entry(runtime.state)
        assert entry["scan_path"] == "src"
        assert entry["deferred_scans_since_boundary"] == 1

    def test_state_aware_peek_resurfaces_skip_on_drain_scan(
        self, tmp_path, monkeypatch
    ):
        """The peek predicts the drain for an unserved queued id.

        The only queued id is absent from state, so the state-aware peek
        already stamps this scan as a boundary scan: resurfacing reads
        the boundary fold inside structural reconcile and the
        threshold-exact skip resurfaces on this scan. The resurfaced
        open work keeps the frozen baseline in place.
        """
        plan = _plan_with_work()
        plan["skipped"] = {
            "issue-2": {
                "issue_id": "issue-2",
                "kind": "temporary",
                "reason": None,
                "note": None,
                "attestation": None,
                "created_at": "2026-01-01T00:00:00Z",
                "review_after": 2,
                "skipped_at_scan": 0,
            }
        }
        self._write_plan(tmp_path, plan)
        state = self._state_with_scores(scan_count=2)
        state["scan_metadata"] = {
            "source": "scan",
            "python": {
                "scan_path": ".",
                "last_scan": "2026-01-01T00:00:00Z",
                "scan_count": 2,
                "deferred_scans_since_boundary": 1,
                "last_deferred_scan": "2025-12-15T00:00:00Z",
            },
        }
        state["scan_count"] = 0
        # Alive in state so only the resurface threshold decides its fate.
        state["work_items"] = {"issue-2": _make_issue(status="open")}
        runtime = _boundary_runtime(tmp_path, state)
        _stub_merge_io(monkeypatch, runtime)
        monkeypatch.setattr(
            "amussis.app.commands.scan.plan_reconcile.append_progression_event",
            lambda *a, **k: None,
        )

        merge_scan_results(runtime, [], {}, None)

        saved = self._read_plan(tmp_path)
        # The threshold-exact skip resurfaced on this scan...
        assert "issue-2" not in saved.get("skipped", {})
        # ...and its open status keeps the frozen baseline unrevealed.
        assert saved["plan_start_scores"] == {
            "strict": 70.0,
            "overall": 75.0,
            "objective": 72.0,
            "verified": 68.0,
        }
        # Resurfacing re-queues issue-2, so the post-structural verdict
        # defers and the correction restamps the deferred fold (the
        # pre-scan deferred count, since this scan did not cross).
        assert _lang_entry(runtime.state)["deferred_scans_since_boundary"] == 1

    def test_deferred_scans_do_not_reattribute_cycle_activity(
        self, tmp_path, monkeypatch
    ):
        """Attribution windows on the boundary: deferred scans report none."""
        plan = _plan_with_work()
        plan["execution_log"] = [
            {
                "action": "resolve",
                "issue_ids": ["orphaned::mod.py::helper"],
                "timestamp": "2026-01-15T00:00:00Z",
                "actor": "user",
            }
        ]
        self._write_plan(tmp_path, plan)
        state = self._state_with_scores()
        state["work_items"] = {
            "orphaned::mod.py::helper": _make_issue(status="open")
        }
        captured: list[dict] = []
        monkeypatch.setattr(
            "amussis.app.commands.scan.plan_reconcile.append_progression_event",
            lambda event, *a, **k: captured.append(event),
        )

        def _scan_complete_events() -> list[dict]:
            return [e for e in captured if e.get("event_type") == "scan_complete"]

        # Two mid-queue scans: neither attributes the cycle's resolve.
        for _ in range(2):
            runtime = self._runtime_obj(tmp_path, state)
            runtime.prev_last_scan = "2026-01-01T00:00:00Z"
            runtime.deferred_scan = True
            runtime.scan_diff = {}
            runtime.prev_dim_scores = None
            runtime.lang = None
            reconcile_mod.reconcile_plan_post_scan(runtime)
        for event in _scan_complete_events():
            payload = event.get("payload") or {}
            assert not payload.get("resolved_ids")
            assert not payload.get("execution_summary")
            assert payload.get("deferred") is True

        # The boundary scan attributes the accumulated window exactly once.
        plan["queue_order"] = ["workflow::run-scan"]
        self._write_plan(tmp_path, plan)
        state["plan"] = plan
        boundary = self._runtime_obj(tmp_path, state)
        boundary.prev_last_scan = "2026-01-01T00:00:00Z"
        boundary.deferred_scan = False
        boundary.scan_diff = {}
        boundary.prev_dim_scores = None
        boundary.lang = None
        reconcile_mod.reconcile_plan_post_scan(boundary)

        events = _scan_complete_events()
        assert events
        payload = events[-1].get("payload") or {}
        assert payload.get("resolved_ids") == ["orphaned::mod.py::helper"]
        assert payload.get("deferred") is False

    def test_mid_queue_scan_defers_skip_resurfacing(self, tmp_path, monkeypatch):
        """A deferred skip resurfaces only at the boundary, not mid-queue."""
        plan = empty_plan()
        # A temporary skip removes the id from queue_order (validator rule).
        plan["queue_order"] = ["issue-2"]
        plan["skipped"] = {
            "issue-1": {
                "issue_id": "issue-1",
                "kind": "temporary",
                "reason": None,
                "note": None,
                "attestation": None,
                "created_at": "2026-01-01T00:00:00Z",
                "review_after": 1,
                "skipped_at_scan": 0,
            }
        }
        self._write_plan(tmp_path, plan)
        state = _make_state(scan_count=1)
        state["issues"] = {
            "issue-1": _make_issue(status="open"),
            "issue-2": _make_issue(status="open"),
        }
        # Shape left by a deferred merge: raw advanced, lifecycle folded.
        state["scan_metadata"] = {
            "source": "scan",
            "deferred_scans_since_boundary": 1,
        }
        monkeypatch.setattr(
            "amussis.app.commands.scan.plan_reconcile.append_progression_event",
            lambda *a, **k: None,
        )

        reconcile_mod.reconcile_plan_post_scan(self._runtime_obj(tmp_path, state))

        saved = self._read_plan(tmp_path)
        assert "issue-1" in saved.get("skipped", {})

        # The next boundary scan recovers the deferred skip: the lag is
        # one scan, not permanent.
        boundary_plan = self._read_plan(tmp_path)
        boundary_plan["queue_order"] = []
        self._write_plan(tmp_path, boundary_plan)
        boundary_state = _make_state(scan_count=2)
        boundary_state["issues"] = {"issue-1": _make_issue(status="open")}
        boundary_state["scan_metadata"] = {"source": "scan"}
        reconcile_mod.reconcile_plan_post_scan(
            self._runtime_obj(tmp_path, boundary_state)
        )
        recovered = self._read_plan(tmp_path)
        assert "issue-1" not in recovered.get("skipped", {})
        assert "issue-1" in recovered.get("queue_order", [])

    def test_queue_empty_scan_resurfaces_due_skip(self, tmp_path, monkeypatch):
        plan = empty_plan()
        plan["queue_order"] = ["workflow::run-scan"]
        plan["skipped"] = {
            "issue-1": {
                "issue_id": "issue-1",
                "kind": "temporary",
                "reason": None,
                "note": None,
                "attestation": None,
                "created_at": "2026-01-01T00:00:00Z",
                "review_after": 1,
                "skipped_at_scan": 0,
            }
        }
        self._write_plan(tmp_path, plan)
        state = _make_state(scan_count=1)
        state["issues"] = {"issue-1": _make_issue(status="open")}
        monkeypatch.setattr(
            "amussis.app.commands.scan.plan_reconcile.append_progression_event",
            lambda *a, **k: None,
        )

        reconcile_mod.reconcile_plan_post_scan(self._runtime_obj(tmp_path, state))

        saved = self._read_plan(tmp_path)
        assert "issue-1" not in saved.get("skipped", {})

    def test_merge_recorder_advances_deferred_counter_not_lifecycle(self):
        state = empty_state()
        state["scan_metadata"] = {
            "source": "scan",
            "python": {
                "scan_path": ".",
                "last_scan": "2026-01-01T00:00:00Z",
                "scan_count": 1,
                "deferred_scans_since_boundary": 0,
                "last_deferred_scan": None,
            },
        }

        _record_scan_metadata(
            state,
            "2026-02-01T00:00:00Z",
            lang="python",
            include_slow=True,
            scan_path=".",
            deferred=True,
        )

        lifecycle, deferred = _lifecycle_counts(state)
        entry = _lang_entry(state)
        assert entry["scan_count"] == 2
        assert lifecycle == 1
        assert deferred == 1
        assert entry["last_scan"] == "2026-01-01T00:00:00Z"
        assert entry["last_deferred_scan"] == "2026-02-01T00:00:00Z"
        assert "measure_only_scans_since_baseline" not in state["scan_metadata"]

    def test_merge_recorder_boundary_clears_deferred_and_legacy_counters(self):
        state = empty_state()
        state["scan_metadata"] = {
            "source": "scan",
            "measure_only_scans_since_baseline": 2,
            "last_measurement_scan": "2026-01-15T00:00:00Z",
            "python": {
                "scan_path": ".",
                "last_scan": "2026-01-01T00:00:00Z",
                "scan_count": 4,
                "deferred_scans_since_boundary": 1,
                "last_deferred_scan": "2026-01-20T00:00:00Z",
            },
        }

        _record_scan_metadata(
            state,
            "2026-02-01T00:00:00Z",
            lang="python",
            include_slow=True,
            scan_path=".",
            deferred=False,
        )

        entry = _lang_entry(state)
        assert entry["scan_count"] == 5
        assert lifecycle_scan_count(state) == 5
        assert entry["last_scan"] == "2026-02-01T00:00:00Z"
        assert entry["deferred_scans_since_boundary"] == 0
        assert entry["last_deferred_scan"] is None
        for key in (
            "measure_only_scans_since_baseline",
            "last_measurement_scan",
        ):
            assert key not in state["scan_metadata"]

    def test_fold_sums_legacy_and_deferred_counters(self):
        state = empty_state()
        state["scan_count"] = 5
        state["scan_metadata"] = {
            "source": "scan",
            "measure_only_scans_since_baseline": 2,
            "deferred_scans_since_boundary": 1,
        }
        assert lifecycle_scan_count(state) == 2

    def test_scan_history_rows_carry_no_measure_stamp(self, tmp_path, monkeypatch):
        state = _assessed_state()
        # Served queued work keeps this a mid-queue scan for the peek.
        state["work_items"] = {
            "orphaned::mod.py::helper": _make_issue(status="open")
        }
        self._write_plan(tmp_path, _plan_with_work())
        runtime = _boundary_runtime(tmp_path, state)
        _stub_merge_io(monkeypatch, runtime)
        monkeypatch.setattr(
            workflow_reporting, "_reconcile_plan_post_scan", lambda rt, **kwargs: None
        )

        merge_scan_results(runtime, [], {}, None)

        history = runtime.state.get("scan_history") or []
        assert history
        assert "measure_only" not in history[-1]
        assert _lang_entry(runtime.state)["deferred_scans_since_boundary"] == 1

    def test_legacy_measurement_fields_survive_load_round_trip(self, tmp_path):
        from amussis.engine._state.persistence import load_state, save_state as _save_state

        state = empty_state()
        state["scan_count"] = 3
        state["last_scan"] = "2026-01-01T00:00:00Z"
        state["scan_metadata"] = {
            "source": "scan",
            "last_measurement_scan": "2026-02-01T00:00:00Z",
            "measure_only_scans_since_baseline": 1,
        }
        _save_state(state, tmp_path / "state.json")

        reloaded = load_state(tmp_path / "state.json")

        assert reloaded["scan_metadata"]["last_measurement_scan"] == "2026-02-01T00:00:00Z"
        assert reloaded["scan_metadata"]["measure_only_scans_since_baseline"] == 1
        # v5 fold: the migrated entry's scan_count (3) still contains the
        # measurement scan; the flat legacy counter folds alongside entries.
        assert lifecycle_scan_count(reloaded) == 2


class _FakeBoundaryLang:
    name = "python"
    zone_map = None
    semantic_corrections: dict = {}
    external_test_file_count = 0

    def __init__(self) -> None:
        self.detector_coverage: dict = {}
        self.coverage_warnings: list = []


def _assessed_state() -> dict:
    state = empty_state()
    state["scan_count"] = 1
    state["last_scan"] = "2026-01-01T00:00:00Z"
    state["subjective_assessments"] = {
        "design_coherence": {
            "score": 80.0,
            "source": "review",
            "assessed_at": "2026-01-01T00:00:00Z",
        }
    }
    return state


def _plan_with_work() -> dict:
    plan = empty_plan()
    plan["queue_order"] = ["orphaned::mod.py::helper"]
    plan["plan_start_scores"] = {
        "strict": 70.0,
        "overall": 75.0,
        "objective": 72.0,
        "verified": 68.0,
    }
    return plan


def _plan_with_start_scores() -> dict:
    return _plan_with_work()


def _boundary_runtime(
    tmp_path: Path, state: dict, *, force_rescan: bool = False
) -> ScanRuntime:
    return ScanRuntime(
        args=argparse.Namespace(
            force_resolve=False,
            force_rescan=force_rescan,
        ),
        state_path=tmp_path / "state.json",
        state=state,
        path=tmp_path,
        config={},
        settings=ConfigView.from_mapping(),
        lang=_FakeBoundaryLang(),
        lang_label="python",
        profile="full",
        effective_include_slow=False,
        zone_overrides=None,
        force_rescan=force_rescan,
    )


def _stub_merge_io(monkeypatch, runtime: ScanRuntime) -> None:
    monkeypatch.setattr(
        workflow_reporting,
        "mutate_state",
        lambda fn, path=None, **kwargs: fn(runtime.state),
    )
    monkeypatch.setattr(
        workflow_reporting, "save_state", lambda *args, **kwargs: None
    )
    monkeypatch.setattr(workflow_reporting, "get_exclusions", lambda: ())
    monkeypatch.setattr(
        workflow_reporting, "get_project_root", lambda: runtime.path
    )
    monkeypatch.setattr(workflow_reporting, "rel", lambda p: ".")


def _lang_entry(state: dict, lang: str = "python") -> dict:
    return scan_metadata_by_lang(state).get(lang, {})


def test_repair_dropped_member_completes_cluster_on_scan_union_path(
    tmp_path: Path, monkeypatch
) -> None:
    """The scan union treats absence from every readable state as evidence."""
    from amussis import state as state_mod

    state = empty_state()
    issue = state_mod.make_issue(
        "test", "test.py", "a", tier=1, confidence="high", summary="a"
    )
    issue["id"] = "a"
    issue["status"] = "fixed"
    state["work_items"]["a"] = issue
    plan = empty_plan()
    plan["queue_order"] = ["a", "b"]
    plan["clusters"] = {
        "c": {"name": "c", "issue_ids": ["a", "b"], "execution_status": "active"}
    }
    save_plan(plan, tmp_path / "state.json")
    runtime = _boundary_runtime(tmp_path, state)
    _stub_merge_io(monkeypatch, runtime)

    merge_scan_results(runtime, [], {}, None)

    reconciled = load_plan(tmp_path / "state.json")
    assert reconciled["clusters"]["c"]["execution_status"] == "done"


def _lifecycle_counts(state: dict) -> tuple[int, int]:
    entries = scan_metadata_by_lang(state)
    if entries:
        deferred = sum(
            value
            for entry in entries.values()
            if isinstance((value := entry.get("deferred_scans_since_boundary")), int)
            and not isinstance(value, bool)
        )
    else:
        metadata = state.get("scan_metadata") or {}
        deferred = metadata.get("deferred_scans_since_boundary")
        deferred = (
            deferred
            if isinstance(deferred, int) and not isinstance(deferred, bool)
            else 0
        )
    return (lifecycle_scan_count(state), deferred)
