"""Direct tests for scan plan reconciliation orchestration.

Tests exercise the real reconciliation logic with realistic plan and state
data structures, mocking only at I/O boundaries (load_plan, save_plan).
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.app.commands.scan.plan_reconcile as reconcile_mod
import amussis.engine._plan.sync.post_scan as post_scan_mod
from amussis.engine._plan.schema import empty_plan
from amussis.engine._plan.schema.constants import QueueSyncResult
from amussis.engine.plan_state import PlanLoadStatus
from amussis.engine._state.progression import append_progression_event, load_progression
from amussis.engine.work_queue import queue_boundary_ready


def _runtime(*, state=None, config=None, force_rescan=False) -> SimpleNamespace:
    return SimpleNamespace(
        state=state or {},
        state_path=Path("/tmp/fake-state.json"),
        config=config or {},
        force_rescan=force_rescan,
    )


def _make_state(
    *,
    issues: dict | None = None,
    overall_score: float | None = None,
    objective_score: float | None = None,
    strict_score: float | None = None,
    verified_strict_score: float | None = None,
    scan_count: int = 1,
    scanned: bool = True,
) -> dict:
    """Build a minimal but realistic state dict.

    ``reconcile_plan_post_scan`` only ever runs inside a scan merge, so the
    default shape carries scan provenance (``last_scan`` makes
    ``scan_source`` report ``"scan"``). ``scanned=False`` models the states a
    baseline writer must NOT trust: a ``plan_reconstruction`` or an
    ``empty_state()`` whose seeded ``0`` placeholders are not measurements.
    """
    state: dict = {
        "issues": issues or {},
        "scan_count": scan_count,
        "dimension_scores": {},
        "subjective_assessments": {},
    }
    if scanned:
        state["last_scan"] = "2026-03-08T00:00:00Z"
    else:
        state["scan_metadata"] = {"source": "plan_reconstruction"}
    if overall_score is not None:
        state["overall_score"] = overall_score
    if objective_score is not None:
        state["objective_score"] = objective_score
    if strict_score is not None:
        state["strict_score"] = strict_score
    if verified_strict_score is not None:
        state["verified_strict_score"] = verified_strict_score
    return state


def _make_issue(
    detector: str = "complexity",
    file: str = "src/app.py",
    status: str = "open",
    **extra,
) -> dict:
    return {"detector": detector, "file": file, "status": status, **extra}


class TestPlanHasUserContent:

    def test_empty_plan_has_no_user_content(self):
        plan = empty_plan()
        assert post_scan_mod.plan_has_user_content(plan) is False

    def test_plan_with_queue_order(self):
        plan = empty_plan()
        plan["queue_order"] = ["issue-1"]
        assert post_scan_mod.plan_has_user_content(plan) is True

    def test_plan_with_overrides(self):
        plan = empty_plan()
        plan["overrides"] = {"issue-1": {"issue_id": "issue-1"}}
        assert post_scan_mod.plan_has_user_content(plan) is True

    def test_plan_with_clusters(self):
        plan = empty_plan()
        plan["clusters"] = {"c1": {"name": "c1", "issue_ids": ["issue-1"]}}
        assert post_scan_mod.plan_has_user_content(plan) is True

    def test_plan_with_skipped(self):
        plan = empty_plan()
        plan["skipped"] = {"issue-1": {
            "issue_id": "issue-1", "kind": "temporary", "skipped_at_scan": 1,
        }}
        assert post_scan_mod.plan_has_user_content(plan) is True

    def test_plan_with_uncommitted_issues(self):
        plan = empty_plan()
        plan["uncommitted_issues"] = ["issue-1"]
        assert post_scan_mod.plan_has_user_content(plan) is True

    def test_empty_collections_are_falsy(self):
        """Empty queue_order, overrides, clusters, skipped all return False."""
        plan = empty_plan()
        plan["queue_order"] = []
        plan["overrides"] = {}
        plan["clusters"] = {}
        plan["skipped"] = {}
        assert post_scan_mod.plan_has_user_content(plan) is False


class TestSeedPlanStartScores:

    def test_seeds_when_plan_start_scores_empty(self):
        plan = empty_plan()
        state = _make_state(
            strict_score=85.0, overall_score=90.0,
            objective_score=88.0, verified_strict_score=80.0,
        )
        assert reconcile_mod._seed_plan_start_scores(plan, state) is True
        assert plan["plan_start_scores"] == {
            "strict": 85.0, "overall": 90.0,
            "objective": 88.0, "verified": 80.0,
        }

    def test_does_not_reseed_when_scores_exist(self):
        plan = empty_plan()
        plan["plan_start_scores"] = {
            "strict": 70.0, "overall": 75.0,
            "objective": 72.0, "verified": 68.0,
        }
        state = _make_state(
            strict_score=85.0, overall_score=90.0,
            objective_score=88.0, verified_strict_score=80.0,
        )
        assert reconcile_mod._seed_plan_start_scores(plan, state) is False
        assert plan["plan_start_scores"]["strict"] == 70.0

    def test_reseeds_when_reset_sentinel(self):
        plan = empty_plan()
        plan["plan_start_scores"] = {"reset": True}
        state = _make_state(
            strict_score=85.0, overall_score=90.0,
            objective_score=88.0, verified_strict_score=80.0,
        )
        assert reconcile_mod._seed_plan_start_scores(plan, state) is True
        assert plan["plan_start_scores"]["strict"] == 85.0
        assert "reset" not in plan["plan_start_scores"]

    def test_returns_false_when_strict_score_is_none(self):
        plan = empty_plan()
        state = _make_state()
        assert reconcile_mod._seed_plan_start_scores(plan, state) is False
        assert plan["plan_start_scores"] == {}

    def test_returns_false_when_existing_is_non_dict(self):
        """Edge case: plan_start_scores set to a non-dict value."""
        plan = empty_plan()
        plan["plan_start_scores"] = "garbage"
        state = _make_state(strict_score=85.0, overall_score=90.0,
                            objective_score=88.0, verified_strict_score=80.0)
        assert reconcile_mod._seed_plan_start_scores(plan, state) is False

    def test_does_not_seed_from_an_unmeasured_reconstructed_state(self):
        """A plan_reconstruction state's seeded 0s are not a measurement.

        ``score_snapshot`` coerces the seeded ``0`` fields to ``0.0`` and the
        ``scores.strict is None`` abstention never fired, so an unmeasured
        state wrote a real ``plan_start_scores`` of zeros. The seed must only
        come from ``measured_score_snapshot``.
        """
        plan = empty_plan()
        state = _make_state(
            scanned=False,
            strict_score=0.0,
            overall_score=0.0,
            objective_score=0.0,
            verified_strict_score=0.0,
        )
        assert reconcile_mod._seed_plan_start_scores(plan, state) is False
        assert plan["plan_start_scores"] == {}


class TestApplyPlanReconciliation:

    def test_supersedes_resolved_issue(self):
        """An issue in queue_order that no longer exists in state should be superseded."""
        plan = empty_plan()
        plan["queue_order"] = ["issue-1", "issue-2"]
        plan["overrides"] = {"issue-1": {"issue_id": "issue-1"}}
        state = _make_state(issues={
            "issue-2": _make_issue(status="open"),
        })
        from amussis.engine._plan.sync.reconcile import reconcile_plan_after_scan
        result = reconcile_plan_after_scan(plan, state)
        assert "issue-1" in result.superseded
        assert "issue-1" in plan["superseded"]
        assert "issue-1" not in plan["queue_order"]
        assert "issue-2" in plan["queue_order"]

    def test_supersedes_disappeared_issue(self):
        """An issue in queue_order that no longer exists should be superseded."""
        plan = empty_plan()
        plan["queue_order"] = ["gone-id"]
        plan["overrides"] = {"gone-id": {"issue_id": "gone-id"}}
        state = _make_state(issues={})
        from amussis.engine._plan.sync.reconcile import reconcile_plan_after_scan
        result = reconcile_plan_after_scan(plan, state)
        assert "gone-id" in result.superseded

    def test_no_changes_when_all_alive(self):
        plan = empty_plan()
        plan["queue_order"] = ["issue-1"]
        plan["overrides"] = {"issue-1": {"issue_id": "issue-1"}}
        state = _make_state(issues={
            "issue-1": _make_issue(status="open"),
        })
        changed, _resurfaced = post_scan_mod.apply_plan_reconciliation(plan, state)
        assert changed is False

    def test_skips_when_no_user_content(self):
        plan = empty_plan()
        state = _make_state()
        changed, _resurfaced = post_scan_mod.apply_plan_reconciliation(plan, state)
        assert changed is False

    def test_purges_semantic_correction_from_uncommitted_only(self):
        plan = empty_plan()
        plan["uncommitted_issues"] = ["schema-drift"]
        state = _make_state(issues={
            "schema-drift": _make_issue(
                status="false_positive",
                resolution_attestation={
                    "kind": "detector_semantic_correction",
                },
            ),
        })

        changed, _resurfaced = post_scan_mod.apply_plan_reconciliation(plan, state)

        assert changed is True
        assert plan["uncommitted_issues"] == []
        assert plan["queue_order"] == []
        assert plan["superseded"] == {}
        assert plan["skipped"] == {}


class TestDisplayReconcileResults:

    def test_reports_subjective_injection(self, capsys):
        plan = empty_plan()
        reconcile_mod._display_reconcile_results(
            reconcile_mod.ReconcileResult(
                subjective=QueueSyncResult(injected=["subjective::naming"])
            ),
            plan,
            mid_cycle=False,
        )
        captured = capsys.readouterr()
        assert "1 subjective" in captured.out

    def test_reports_resurfaced(self, capsys):
        plan = empty_plan()
        reconcile_mod._display_reconcile_results(
            reconcile_mod.ReconcileResult(
                subjective=QueueSyncResult(resurfaced=["subjective::naming"])
            ),
            plan,
            mid_cycle=False,
        )
        captured = capsys.readouterr()
        assert "resurfaced" in captured.out.lower()

    def test_reports_pruned(self, capsys):
        plan = empty_plan()
        reconcile_mod._display_reconcile_results(
            reconcile_mod.ReconcileResult(
                subjective=QueueSyncResult(pruned=["subjective::naming"])
            ),
            plan,
            mid_cycle=False,
        )
        captured = capsys.readouterr()
        assert "refreshed" in captured.out.lower() or "removed" in captured.out.lower()

    def test_reports_create_plan(self, capsys):
        plan = empty_plan()
        reconcile_mod._display_reconcile_results(
            reconcile_mod.ReconcileResult(
                create_plan=QueueSyncResult(injected=["workflow::create-plan"])
            ),
            plan,
            mid_cycle=False,
        )
        captured = capsys.readouterr()
        assert "create the execution plan next" in captured.out.lower()

    def test_reports_auto_resolved_score_checkpoint(self, capsys):
        plan = empty_plan()
        reconcile_mod._display_reconcile_results(
            reconcile_mod.ReconcileResult(
                communicate_score=QueueSyncResult(
                    auto_resolved=["workflow::communicate-score"]
                ),
                checkpoint_plan_start={"strict": 81.4},
            ),
            plan,
            mid_cycle=False,
        )
        captured = capsys.readouterr()
        assert "score checkpoint saved" in captured.out.lower()
        assert "81.4" in captured.out

    def test_checkpoint_message_uses_the_snapshot_not_cleared_scores(self, capsys):
        """The checkpoint value must survive post-reconcile clearing.

        ``_clear_plan_start_scores_if_queue_empty`` can wipe
        ``plan_start_scores`` after the checkpoint snapshot was taken, so
        reading the plan here printed a bare "score checkpoint saved" and hid
        the value the checkpoint actually recorded.
        """
        plan = empty_plan()
        plan["plan_start_scores"] = {}
        reconcile_mod._display_reconcile_results(
            reconcile_mod.ReconcileResult(
                communicate_score=QueueSyncResult(
                    auto_resolved=["workflow::communicate-score"]
                ),
                checkpoint_plan_start={"strict": 74.5},
            ),
            plan,
            mid_cycle=False,
        )
        captured = capsys.readouterr()
        assert "74.5" in captured.out

    def test_reports_mid_cycle_skip(self, capsys):
        plan = empty_plan()
        reconcile_mod._display_reconcile_results(
            reconcile_mod.ReconcileResult(),
            plan,
            mid_cycle=True,
        )
        captured = capsys.readouterr()
        assert "mid-cycle scan" in captured.out

    def test_reports_auto_cluster_changes_at_boundary(self, capsys):
        plan = empty_plan()
        reconcile_mod._display_reconcile_results(
            reconcile_mod.ReconcileResult(auto_cluster_changes=3),
            plan,
            mid_cycle=False,
        )
        captured = capsys.readouterr()
        assert "3" in captured.out
        assert "auto-cluster" in captured.out.lower()

    def test_reports_pruned_queue_entries(self, capsys):
        plan = empty_plan()
        reconcile_mod._display_reconcile_results(
            reconcile_mod.ReconcileResult(
                queue_entries_pruned=["stale-1", "stale-2"]
            ),
            plan,
            mid_cycle=False,
        )
        captured = capsys.readouterr()
        assert "pruned" in captured.out.lower()
        assert "2" in captured.out

    def test_reports_phase_cleanup_pruned(self, capsys):
        plan = empty_plan()
        reconcile_mod._display_reconcile_results(
            reconcile_mod.ReconcileResult(
                phase_cleanup_pruned=["workflow::run-scan"]
            ),
            plan,
            mid_cycle=False,
        )
        captured = capsys.readouterr()
        assert "phase" in captured.out.lower()
        assert "pruned" in captured.out.lower()

    def test_reports_workflow_injected_by_communicate_score(self, capsys):
        plan = empty_plan()
        reconcile_mod._display_reconcile_results(
            reconcile_mod.ReconcileResult(
                communicate_score=QueueSyncResult(
                    injected=["workflow::communicate-score"]
                )
            ),
            plan,
            mid_cycle=False,
        )
        captured = capsys.readouterr()
        assert "injected" in captured.out.lower()
        assert "1" in captured.out

    def test_indicator_lists_only_effects_that_occurred(self, capsys):
        plan = empty_plan()
        reconcile_mod._display_reconcile_results(
            reconcile_mod.ReconcileResult(auto_cluster_changes=2),
            plan,
            mid_cycle=False,
        )
        captured = capsys.readouterr()
        assert "auto-cluster" in captured.out.lower()
        assert "pruned" not in captured.out.lower()
        assert "injected" not in captured.out.lower()

    def test_reports_protected_triage_flipped(self, capsys):
        plan = empty_plan()
        reconcile_mod._display_reconcile_results(
            reconcile_mod.ReconcileResult(
                protected_triage_flipped=["review::naming", "concerns::x"]
            ),
            plan,
            mid_cycle=False,
        )
        captured = capsys.readouterr()
        assert "protected" in captured.out.lower()
        assert "flipped" in captured.out.lower()
        assert "2" in captured.out

    def test_silent_when_reconcile_changed_nothing(self, capsys):
        plan = empty_plan()
        reconcile_mod._display_reconcile_results(
            reconcile_mod.ReconcileResult(),
            plan,
            mid_cycle=False,
        )
        captured = capsys.readouterr()
        assert captured.out == ""


class TestIsMidCycleScan:

    def test_false_when_cycle_not_active(self):
        plan = empty_plan()
        state = _make_state()

        assert reconcile_mod._is_mid_cycle_scan(plan, state) is False

    def test_false_when_only_synthetic_or_skipped_items_remain(self):
        plan = empty_plan()
        plan["plan_start_scores"] = {"strict": 80.0}
        plan["queue_order"] = [
            "workflow::communicate-score",
            "issue-1",
        ]
        plan["skipped"] = {
            "issue-1": {
                "issue_id": "issue-1",
                "kind": "temporary",
                "skipped_at_scan": 1,
            }
        }
        state = _make_state()

        assert reconcile_mod._is_mid_cycle_scan(plan, state) is False

    def test_true_when_substantive_queue_item_remains(self):
        plan = empty_plan()
        plan["plan_start_scores"] = {"strict": 80.0}
        plan["queue_order"] = ["workflow::communicate-score", "issue-1"]
        state = _make_state(
            issues={
                "issue-1": {
                    "id": "issue-1",
                    "detector": "unused",
                    "file": "src/app.py",
                    "status": "open",
                    "tier": 1,
                    "confidence": "high",
                    "summary": "issue-1",
                    "detail": {},
                }
            }
        )

        assert reconcile_mod._is_mid_cycle_scan(plan, state) is True

    def test_false_when_queued_id_is_unserved_in_state(self):
        """A queued fixed/suppressed id must not claim a mid-cycle skip.

        The display gate shares the scan peek's boundary predicate:
        queued ids the snapshot cannot serve do not hold the cycle, so
        the scan is the boundary scan even though the raw queue string
        list is non-empty.
        """
        for mutate in (
            lambda issue: issue.update(status="fixed"),
            lambda issue: issue.update(suppressed=True),
        ):
            plan = empty_plan()
            plan["plan_start_scores"] = {"strict": 80.0}
            plan["queue_order"] = ["issue-1"]
            issue = {
                "id": "issue-1",
                "detector": "unused",
                "file": "src/app.py",
                "status": "open",
                "tier": 1,
                "confidence": "high",
                "summary": "issue-1",
                "detail": {},
            }
            mutate(issue)
            state = _make_state(issues={"issue-1": issue})

            assert reconcile_mod._is_mid_cycle_scan(plan, state) is False

    def test_true_when_queued_id_owned_by_readable_sibling(self, tmp_path: Path):
        """A queued id in a readable sibling state holds the display gate."""
        plan = empty_plan()
        plan["plan_start_scores"] = {"strict": 80.0}
        plan["queue_order"] = ["unused::src/lib.rs::helper"]
        state_path = tmp_path / "state-python.json"
        state_path.write_text(json.dumps({"work_items": {}}))
        (tmp_path / "state-rust.json").write_text(
            json.dumps(
                {
                    "work_items": {
                        "unused::src/lib.rs::helper": {
                            "id": "unused::src/lib.rs::helper",
                            "detector": "unused",
                            "file": "src/lib.rs",
                            "status": "open",
                        }
                    }
                }
            )
        )
        state = _make_state()

        assert reconcile_mod._is_mid_cycle_scan(plan, state) is False
        assert reconcile_mod._is_mid_cycle_scan(plan, state, state_path) is True


class TestSyncPlanStartScoresAndLog:

    def test_seeds_and_appends_log(self, monkeypatch):
        plan = empty_plan()
        state = _make_state(
            strict_score=85.0, overall_score=90.0,
            objective_score=88.0, verified_strict_score=80.0,
        )
        monkeypatch.setattr(
            "amussis.app.commands.helpers.queue_progress.plan_aware_queue_breakdown",
            lambda s, p: SimpleNamespace(objective_actionable=2, queue_total=2),
        )
        changed = reconcile_mod._sync_plan_start_scores_and_log(plan, state)
        assert changed is True
        assert plan["plan_start_scores"]["strict"] == 85.0
        log_actions = [e["action"] for e in plan["execution_log"]]
        assert "seed_start_scores" in log_actions

    def test_no_change_when_already_seeded(self, monkeypatch):
        plan = empty_plan()
        plan["plan_start_scores"] = {
            "strict": 70.0, "overall": 75.0,
            "objective": 72.0, "verified": 68.0,
        }
        state = _make_state(
            strict_score=85.0, overall_score=90.0,
            objective_score=88.0, verified_strict_score=80.0,
        )
        monkeypatch.setattr(
            "amussis.app.commands.scan.plan_reconcile_scores."
            "_clear_plan_start_scores_if_queue_empty",
            lambda state, plan: False,
        )
        changed = reconcile_mod._sync_plan_start_scores_and_log(plan, state)
        assert changed is False
        assert plan["execution_log"] == []

    def test_clears_when_queue_empty(self, monkeypatch):
        plan = empty_plan()
        plan["plan_start_scores"] = {
            "strict": 70.0, "overall": 75.0,
            "objective": 72.0, "verified": 68.0,
        }
        state = _make_state()

        monkeypatch.setattr(
            "amussis.app.commands.helpers.queue_progress.plan_aware_queue_breakdown",
            lambda s, p: SimpleNamespace(objective_actionable=0, queue_total=0, lifecycle_phase="execution"),
        )
        changed = reconcile_mod._sync_plan_start_scores_and_log(plan, state)
        assert changed is True
        assert plan["plan_start_scores"] == {}
        assert state["_plan_start_scores_for_reveal"]["strict"] == 70.0
        log_actions = [e["action"] for e in plan["execution_log"]]
        assert "clear_start_scores" in log_actions


class TestReconcilePlanPostScanProgression:

    def test_emits_plan_checkpoint_on_scan_boundary_without_subjective_queue(
        self,
        monkeypatch,
        tmp_path: Path,
    ) -> None:
        progression_file = tmp_path / "progression.jsonl"
        plan = empty_plan()
        plan["plan_start_scores"] = {
            "strict": 70.0,
            "overall": 72.0,
            "objective": 80.0,
            "verified": 68.0,
        }
        plan["execution_log"] = [
            {
                "timestamp": "2026-01-02T00:00:00Z",
                "action": "resolve",
                "issue_ids": ["issue-before"],
            },
            {
                "timestamp": "2026-01-04T00:00:00Z",
                "action": "resolve",
                "issue_ids": ["issue-after"],
            },
            {
                "timestamp": "2026-01-05T00:00:00Z",
                "action": "done",
                "issue_ids": ["issue-done"],
            },
            {
                "timestamp": "2026-01-06T00:00:00Z",
                "action": "skip",
                "issue_ids": ["issue-skip"],
            },
        ]
        runtime = _runtime(
            state=_make_state(
                strict_score=74.5,
                overall_score=76.0,
                objective_score=90.0,
                verified_strict_score=73.5,
            )
        )
        append_progression_event(
            {
                "event_type": "plan_checkpoint",
                "timestamp": "2026-01-03T00:00:00Z",
                "schema_version": 1,
                "payload": {},
            },
            path=progression_file,
        )

        monkeypatch.setattr(
            post_scan_mod,
            "resolve_plan_load_status",
            lambda _path=None: PlanLoadStatus(plan=plan, degraded=False),
        )
        monkeypatch.setattr(
            "amussis.engine._state.progression_io.progression_path",
            lambda: progression_file,
        )
        monkeypatch.setattr(post_scan_mod, "apply_plan_reconciliation", lambda **_kwargs: (False, 0))
        monkeypatch.setattr(reconcile_mod, "_sync_postflight_scan_completion_and_log", lambda *args, **kwargs: False)
        monkeypatch.setattr(reconcile_mod, "append_log_entry", lambda *_a, **_k: None)
        monkeypatch.setattr(reconcile_mod, "_display_reconcile_results", lambda *_a, **_k: None)
        monkeypatch.setattr(reconcile_mod, "maybe_append_entered_planning", lambda *_a, **_k: None)

        def fake_reconcile(_plan, _state, **_kwargs):
            _plan["plan_start_scores"] = {
                "strict": 74.5,
                "overall": 76.0,
                "objective": 90.0,
                "verified": 73.5,
            }
            _plan["previous_plan_start_scores"] = {
                "strict": 70.0,
                "overall": 72.0,
                "objective": 80.0,
                "verified": 68.0,
            }
            return reconcile_mod.ReconcileResult(
                communicate_score=QueueSyncResult(
                    auto_resolved=["workflow::communicate-score"]
                ),
                checkpoint_plan_start=dict(_plan["plan_start_scores"]),
                checkpoint_prev_start=dict(_plan["previous_plan_start_scores"]),
            )

        monkeypatch.setattr(post_scan_mod, "reconcile_plan", fake_reconcile)
        monkeypatch.setattr(
            reconcile_mod,
            "_sync_plan_start_scores_and_log",
            lambda _plan, _state: (
                _plan.__setitem__("plan_start_scores", {})
                or _plan.__setitem__("previous_plan_start_scores", {})
                or True
            ),
        )
        monkeypatch.setattr(
            post_scan_mod,
            "save_state",
            lambda _state, _path=None, **_kwargs: None,
        )

        reconcile_mod.reconcile_plan_post_scan(runtime)

        events = load_progression(progression_file)
        checkpoint = [e for e in events if e["event_type"] == "plan_checkpoint"][-1]
        payload = checkpoint["payload"]
        assert payload["trigger"] == "no_subjective_review_needed"
        assert checkpoint["source_command"] == "scan"
        assert "source_command" not in payload
        assert payload["plan_start_scores"]["strict"] == 74.5
        assert payload["previous_plan_start_scores"]["strict"] == 70.0
        assert payload["queue_summary"] == {}
        assert payload["resolved_since_last"] == ["issue-after", "issue-done"]
        assert payload["skipped_since_last"] == ["issue-skip"]
        assert payload["execution_summary"] == {
            "resolve": 1,
            "done": 1,
            "skip": 1,
        }

    def test_boundary_reopen_after_reconcile_republishes_scores(
        self,
        monkeypatch,
        tmp_path: Path,
    ) -> None:
        """Kills: stats_fresh=True persisted after the boundary pipeline reopened an item."""
        plan = empty_plan()
        state = _make_state(
            issues={"review::naming": _make_issue(detector="review", status="triaged_out")},
            overall_score=42.0,
            objective_score=42.0,
            strict_score=42.0,
            verified_strict_score=42.0,
        )
        state["potentials"] = {"python": {"smells": 1}}
        runtime = _runtime(state=state)
        saved: dict = {}

        monkeypatch.setattr(
            post_scan_mod,
            "resolve_plan_load_status",
            lambda _path=None: PlanLoadStatus(plan=plan, degraded=False),
        )
        monkeypatch.setattr(
            "amussis.engine._state.progression_io.progression_path",
            lambda: tmp_path / "progression.jsonl",
        )
        monkeypatch.setattr(
            post_scan_mod, "apply_plan_reconciliation", lambda **_kwargs: (False, 0)
        )
        monkeypatch.setattr(
            reconcile_mod,
            "_sync_postflight_scan_completion_and_log",
            lambda *args, **kwargs: False,
        )
        monkeypatch.setattr(reconcile_mod, "append_log_entry", lambda *_a, **_k: None)
        monkeypatch.setattr(
            reconcile_mod, "_display_reconcile_results", lambda *_a, **_k: None
        )
        monkeypatch.setattr(
            reconcile_mod, "maybe_append_entered_planning", lambda *_a, **_k: None
        )

        def fake_reconcile(_plan, state_, **_kwargs):
            state_["issues"]["review::naming"]["status"] = "open"
            return reconcile_mod.ReconcileResult()

        monkeypatch.setattr(post_scan_mod, "reconcile_plan", fake_reconcile)
        monkeypatch.setattr(
            post_scan_mod,
            "save_state",
            lambda state_, _path=None, **_kwargs: saved.update(state_),
        )

        reconcile_mod.reconcile_plan_post_scan(runtime)

        assert saved.get("strict_score") not in (None, 42.0)


    def test_emits_full_checkpoint_delta_when_no_prior_checkpoint_exists(
        self,
        monkeypatch,
        tmp_path: Path,
    ) -> None:
        progression_file = tmp_path / "progression.jsonl"
        plan = empty_plan()
        plan["plan_start_scores"] = {"strict": 70.0}
        plan["execution_log"] = [
            {
                "timestamp": "2026-01-02T00:00:00Z",
                "action": "resolve",
                "issue_ids": ["issue-1"],
            },
            {
                "timestamp": "2026-01-03T00:00:00Z",
                "action": "done",
                "issue_ids": ["issue-2"],
            },
            {
                "timestamp": "2026-01-04T00:00:00Z",
                "action": "skip",
                "issue_ids": ["issue-3"],
            },
        ]
        runtime = _runtime(
            state=_make_state(
                strict_score=74.5,
                overall_score=76.0,
                objective_score=90.0,
                verified_strict_score=73.5,
            )
        )

        monkeypatch.setattr(
            post_scan_mod,
            "resolve_plan_load_status",
            lambda _path=None: PlanLoadStatus(plan=plan, degraded=False),
        )
        monkeypatch.setattr(
            "amussis.engine._state.progression_io.progression_path",
            lambda: progression_file,
        )
        monkeypatch.setattr(post_scan_mod, "apply_plan_reconciliation", lambda **_kwargs: (False, 0))
        monkeypatch.setattr(reconcile_mod, "_sync_postflight_scan_completion_and_log", lambda *args, **kwargs: False)
        monkeypatch.setattr(reconcile_mod, "append_log_entry", lambda *_a, **_k: None)
        monkeypatch.setattr(reconcile_mod, "_display_reconcile_results", lambda *_a, **_k: None)
        monkeypatch.setattr(reconcile_mod, "maybe_append_entered_planning", lambda *_a, **_k: None)

        def fake_reconcile(_plan, _state, **_kwargs):
            _plan["plan_start_scores"] = {"strict": 74.5}
            _plan["previous_plan_start_scores"] = {"strict": 70.0}
            return reconcile_mod.ReconcileResult(
                communicate_score=QueueSyncResult(
                    auto_resolved=["workflow::communicate-score"]
                ),
                checkpoint_plan_start={"strict": 74.5},
                checkpoint_prev_start={"strict": 70.0},
            )

        monkeypatch.setattr(post_scan_mod, "reconcile_plan", fake_reconcile)
        monkeypatch.setattr(
            reconcile_mod,
            "_sync_plan_start_scores_and_log",
            lambda _plan, _state: (
                _plan.__setitem__("plan_start_scores", {})
                or _plan.__setitem__("previous_plan_start_scores", {})
                or True
            ),
        )
        monkeypatch.setattr(
            post_scan_mod,
            "save_state",
            lambda _state, _path=None, **_kwargs: None,
        )

        reconcile_mod.reconcile_plan_post_scan(runtime)

        events = load_progression(progression_file)
        checkpoint = [e for e in events if e["event_type"] == "plan_checkpoint"][-1]
        payload = checkpoint["payload"]
        assert payload["resolved_since_last"] == ["issue-1", "issue-2"]
        assert payload["skipped_since_last"] == ["issue-3"]
        assert payload["execution_summary"] == {
            "resolve": 1,
            "done": 1,
            "skip": 1,
        }

    def test_does_not_emit_plan_checkpoint_when_subjective_review_is_now_queued(
        self,
        monkeypatch,
        tmp_path: Path,
    ) -> None:
        progression_file = tmp_path / "progression.jsonl"
        plan = empty_plan()
        plan["plan_start_scores"] = {"strict": 70.0}
        runtime = _runtime(state=_make_state(strict_score=74.5))

        monkeypatch.setattr(
            post_scan_mod,
            "resolve_plan_load_status",
            lambda _path=None: PlanLoadStatus(plan=plan, degraded=False),
        )
        monkeypatch.setattr(
            "amussis.engine._state.progression_io.progression_path",
            lambda: progression_file,
        )
        monkeypatch.setattr(post_scan_mod, "apply_plan_reconciliation", lambda **_kwargs: (False, 0))
        monkeypatch.setattr(reconcile_mod, "_sync_plan_start_scores_and_log", lambda *_a, **_k: False)
        monkeypatch.setattr(reconcile_mod, "_sync_postflight_scan_completion_and_log", lambda *args, **kwargs: False)
        monkeypatch.setattr(reconcile_mod, "_display_reconcile_results", lambda *_a, **_k: None)
        monkeypatch.setattr(reconcile_mod, "maybe_append_entered_planning", lambda *_a, **_k: None)
        monkeypatch.setattr(
            post_scan_mod,
            "save_state",
            lambda _state, _path=None, **_kwargs: None,
        )
        monkeypatch.setattr(
            post_scan_mod,
            "reconcile_plan",
            lambda _plan, _state, **_kwargs: (
                _plan["queue_order"].append("subjective::naming_quality")
                or reconcile_mod.ReconcileResult(communicate_score=QueueSyncResult())
            ),
        )

        reconcile_mod.reconcile_plan_post_scan(runtime)

        events = load_progression(progression_file)
        assert not any(e["event_type"] == "plan_checkpoint" for e in events)

    def test_does_not_emit_plan_checkpoint_when_boundary_not_crossed(
        self,
        monkeypatch,
        tmp_path: Path,
    ) -> None:
        progression_file = tmp_path / "progression.jsonl"
        plan = empty_plan()
        plan["queue_order"] = ["unused::dead-import"]
        # A served queued id keeps this scan mid-cycle; an absent queued
        # id would be unserved and the boundary would cross.
        live_issue = {
            "id": "unused::dead-import",
            "detector": "unused",
            "status": "open",
            "file": "src/app.py",
            "tier": 1,
            "confidence": "high",
            "summary": "unused::dead-import",
            "detail": {},
        }
        runtime = _runtime(
            state=_make_state(
                issues={"unused::dead-import": live_issue}, strict_score=74.5
            )
        )

        monkeypatch.setattr(
            post_scan_mod,
            "resolve_plan_load_status",
            lambda _path=None: PlanLoadStatus(plan=plan, degraded=False),
        )
        monkeypatch.setattr(
            "amussis.engine._state.progression_io.progression_path",
            lambda: progression_file,
        )
        monkeypatch.setattr(post_scan_mod, "apply_plan_reconciliation", lambda **_kwargs: (False, 0))
        monkeypatch.setattr(reconcile_mod, "_sync_plan_start_scores_and_log", lambda *_a, **_k: False)
        monkeypatch.setattr(reconcile_mod, "_sync_postflight_scan_completion_and_log", lambda *args, **kwargs: False)
        monkeypatch.setattr(reconcile_mod, "maybe_append_entered_planning", lambda *_a, **_k: None)
        monkeypatch.setattr(
            post_scan_mod,
            "save_state",
            lambda _state, _path=None, **_kwargs: None,
        )

        reconcile_mod.reconcile_plan_post_scan(runtime)

        events = load_progression(progression_file)
        assert not any(e["event_type"] == "plan_checkpoint" for e in events)

    def test_does_not_emit_plan_checkpoint_when_communicate_score_was_already_resolved(
        self,
        monkeypatch,
        tmp_path: Path,
    ) -> None:
        progression_file = tmp_path / "progression.jsonl"
        plan = empty_plan()
        plan["previous_plan_start_scores"] = {"strict": 70.0}
        runtime = _runtime(state=_make_state(strict_score=74.5))

        monkeypatch.setattr(
            post_scan_mod,
            "resolve_plan_load_status",
            lambda _path=None: PlanLoadStatus(plan=plan, degraded=False),
        )
        monkeypatch.setattr(
            "amussis.engine._state.progression_io.progression_path",
            lambda: progression_file,
        )
        monkeypatch.setattr(post_scan_mod, "apply_plan_reconciliation", lambda **_kwargs: (False, 0))
        monkeypatch.setattr(reconcile_mod, "_sync_plan_start_scores_and_log", lambda *_a, **_k: False)
        monkeypatch.setattr(reconcile_mod, "_sync_postflight_scan_completion_and_log", lambda *args, **kwargs: False)
        monkeypatch.setattr(reconcile_mod, "_display_reconcile_results", lambda *_a, **_k: None)
        monkeypatch.setattr(reconcile_mod, "maybe_append_entered_planning", lambda *_a, **_k: None)
        monkeypatch.setattr(
            post_scan_mod,
            "save_state",
            lambda _state, _path=None, **_kwargs: None,
        )
        monkeypatch.setattr(
            post_scan_mod,
            "reconcile_plan",
            lambda _plan, _state, **_kwargs: reconcile_mod.ReconcileResult(
                communicate_score=QueueSyncResult()
            ),
        )

        reconcile_mod.reconcile_plan_post_scan(runtime)

        events = load_progression(progression_file)
        assert not any(e["event_type"] == "plan_checkpoint" for e in events)


def test_deeply_nested_sibling_state_is_unreadable_not_a_crash(tmp_path: Path) -> None:
    """A deeply nested sibling fails closed instead of raising ``RecursionError``.

    ``json.loads`` raises ``RecursionError`` (a ``RuntimeError``) on deep
    nesting, outside the old sibling-read catch; the reconcile pass must treat
    the file as possibly holding ids and leave it untouched, like any other
    unreadable sibling.
    """
    state_path = tmp_path / "state-python.json"
    state_path.write_text(json.dumps({"work_items": {}}))
    sibling = tmp_path / "state-rust.json"
    sibling.write_text("[" * 200_000 + "]" * 200_000)
    before = sibling.read_bytes()

    known_ids, has_unreadable = post_scan_mod.collect_known_issue_ids(
        state_path, {"work_items": {}}
    )

    assert known_ids == set()
    assert has_unreadable is True
    assert sibling.read_bytes() == before


def test_readable_sibling_ids_join_known_ids(tmp_path: Path) -> None:
    """Readable ``state-<lang>.json`` siblings contribute their issue ids."""
    state_path = tmp_path / "state-python.json"
    state_path.write_text(json.dumps({"work_items": {"unused::src/app.py::a": {}}}))
    (tmp_path / "state-rust.json").write_text(
        json.dumps(
            {
                "work_items": {
                    "unused::src/lib.rs::helper": {},
                    "": {},
                }
            }
        )
    )
    (tmp_path / "state-go.json").write_text(
        json.dumps({"issues": {"unused::main.go::helper": {}}})
    )

    known_ids, has_unreadable = post_scan_mod.collect_known_issue_ids(
        state_path, {"work_items": {"unused::src/app.py::a": {}}}
    )

    assert known_ids == {
        "unused::src/app.py::a",
        "unused::src/lib.rs::helper",
        "unused::main.go::helper",
    }
    assert has_unreadable is False


def test_readable_sibling_queued_id_holds_queue_boundary(tmp_path: Path) -> None:
    """Production wiring: collect + boundary share the sibling layout.

    One plan is shared across per-language state files, so a queued id
    this state's document never heard of but a readable sibling owns
    must hold the cycle boundary — the pre-fix own-ids-only wiring
    read the same queue as drained.
    """
    queued_id = "unused::src/lib.rs::helper"
    state_path = tmp_path / "state-python.json"
    state_path.write_text(json.dumps({"work_items": {}}))
    (tmp_path / "state-rust.json").write_text(
        json.dumps(
            {
                "work_items": {
                    queued_id: {
                        "id": queued_id,
                        "detector": "unused",
                        "file": "src/lib.rs",
                        "status": "open",
                    }
                }
            }
        )
    )
    plan = empty_plan()
    plan["plan_start_scores"] = {"strict": 80.0}
    plan["queue_order"] = [queued_id]
    state = {"issues": {}, "work_items": {}}

    known_ids, has_unreadable = post_scan_mod.collect_known_issue_ids(
        state_path, state
    )

    assert has_unreadable is False
    assert (
        queue_boundary_ready(
            state,
            plan,
            other_state_ids=known_ids,
            has_unreadable_sibling=has_unreadable,
        )
        is False
    )
    # Contrast pin: own-state ids alone cannot see the sibling's work.
    assert queue_boundary_ready(state, plan, other_state_ids=set()) is True


def test_malformed_sibling_fails_closed_at_the_boundary(tmp_path: Path) -> None:
    """An unparseable sibling keeps absent queued ids substantive."""
    queued_id = "unused::src/lib.rs::helper"
    state_path = tmp_path / "state-python.json"
    state_path.write_text(json.dumps({"work_items": {}}))
    (tmp_path / "state-rust.json").write_text("{not json")
    plan = empty_plan()
    plan["plan_start_scores"] = {"strict": 80.0}
    plan["queue_order"] = [queued_id]
    state = {"issues": {}, "work_items": {}}

    known_ids, has_unreadable = post_scan_mod.collect_known_issue_ids(
        state_path, state
    )

    assert has_unreadable is True
    assert (
        queue_boundary_ready(
            state,
            plan,
            other_state_ids=known_ids,
            has_unreadable_sibling=has_unreadable,
        )
        is False
    )


@pytest.mark.parametrize(
    "sibling_payload",
    [{}, {"unrelated": 1}, {"work_items": "not-a-mapping"}],
)
def test_sibling_without_issue_mapping_fails_closed(
    tmp_path: Path, sibling_payload: dict
) -> None:
    """A parsed sibling with no issue mapping is not a readable state.

    It may own queued ids this state cannot see, so the boundary
    fails closed. An empty mapping is readable-but-empty by contrast.
    """
    state_path = tmp_path / "state-python.json"
    state_path.write_text(json.dumps({"work_items": {}}))
    (tmp_path / "state-rust.json").write_text(json.dumps(sibling_payload))

    _known_ids, has_unreadable = post_scan_mod.collect_known_issue_ids(
        state_path, {"work_items": {}}
    )

    assert has_unreadable is True


def test_sibling_failures_warn_naming_the_file(tmp_path: Path, caplog) -> None:
    """Malformed/keyless siblings fail closed *and* warn naming the file."""
    state_path = tmp_path / "state-python.json"
    state_path.write_text(json.dumps({"work_items": {}}))
    (tmp_path / "state-rust.json").write_text("{not json")
    (tmp_path / "state-go.json").write_text(json.dumps({"unrelated": 1}))

    with caplog.at_level(logging.WARNING, logger=post_scan_mod.__name__):
        _known_ids, has_unreadable = post_scan_mod.collect_known_issue_ids(
            state_path, {"work_items": {}}
        )

    assert has_unreadable is True
    assert "state-rust.json" in caplog.text
    assert "state-go.json" in caplog.text


def test_oversized_sibling_fails_closed_without_parsing_prefix(
    tmp_path: Path, monkeypatch, caplog
) -> None:
    """A sibling past the read cap is unreadable (fail closed), warned
    by name, and never parsed from a partial prefix — even when the
    prefix alone is valid JSON carrying ids."""
    assert post_scan_mod._SIBLING_STATE_MAX_BYTES == 64 * 1024 * 1024
    monkeypatch.setattr(post_scan_mod, "_SIBLING_STATE_MAX_BYTES", 32)
    state_path = tmp_path / "state-python.json"
    state_path.write_text(json.dumps({"work_items": {}}))
    payload = json.dumps(
        {"work_items": {"unused::src/lib.rs::helper": {}}, "pad": "x" * 64}
    )
    (tmp_path / "state-rust.json").write_text(payload)

    with caplog.at_level(logging.WARNING, logger=post_scan_mod.__name__):
        known_ids, has_unreadable = post_scan_mod.collect_known_issue_ids(
            state_path, {"work_items": {}}
        )

    assert has_unreadable is True
    assert known_ids == set()
    assert "state-rust.json" in caplog.text


def test_sibling_with_empty_issue_mapping_is_readable(tmp_path: Path) -> None:
    state_path = tmp_path / "state-python.json"
    state_path.write_text(json.dumps({"work_items": {}}))
    (tmp_path / "state-rust.json").write_text(json.dumps({"work_items": {}}))

    known_ids, has_unreadable = post_scan_mod.collect_known_issue_ids(
        state_path, {"work_items": {}}
    )

    assert known_ids == set()
    assert has_unreadable is False


class TestPersistStateOnlyAfterStatusSync:
    """The reconciler writes state only when it actually changed a status.

    The scan already persisted the merged document; rewriting it unconditionally
    here made every scan pay a second serialization + backup-exempt write for a
    document that was already on disk.
    """

    def _run(self, monkeypatch, tmp_path: Path, sync):
        runtime = SimpleNamespace(
            state=_make_state(issues={"issue-a": _make_issue(status="open")}),
            state_path=tmp_path / "state-python.json",
            config={},
            force_rescan=False,
        )
        progression_file = tmp_path / "progression.jsonl"
        monkeypatch.setattr(
            "amussis.engine._state.progression_io.progression_path",
            lambda: progression_file,
        )
        monkeypatch.setattr(
            post_scan_mod,
            "resolve_plan_load_status",
            lambda _path=None: PlanLoadStatus(plan=empty_plan(), degraded=False),
        )
        monkeypatch.setattr(
            post_scan_mod,
            "save_state",
            lambda _state, _path=None, **_kwargs: None,
        )
        monkeypatch.setattr(
            post_scan_mod, "apply_plan_reconciliation", sync
        )
        calls: list[int] = []
        post_scan_mod.reconcile_plan_post_scan(
            plan_path=tmp_path / "plan.json",
            state=runtime.state,
            state_path=runtime.state_path,
            config=runtime.config,
            force_rescan=runtime.force_rescan,
            persist_state=lambda: calls.append(1),
            sync_cycle_meta=lambda _plan, _state, _boundary=False: (False, False),
            on_boundary_verdict=lambda _boundary: None,
        )
        return calls

    def test_no_write_when_the_sync_changed_nothing(
        self, monkeypatch, tmp_path: Path
    ) -> None:
        calls = self._run(
            monkeypatch, tmp_path, lambda **kw: (True, 0)
        )
        assert calls == []

    def test_write_when_the_sync_changed_a_status(
        self, monkeypatch, tmp_path: Path
    ) -> None:
        def sync(**kw):
            state = kw["state"]
            items = state.get("work_items") or state.get("issues") or {}
            items["issue-a"]["status"] = "auto_resolved"
            return True, 0

        calls = self._run(monkeypatch, tmp_path, sync)
        assert calls == [1]


class TestPeekScanDeferred:
    """The pre-merge peek keys on served queue work, not raw queue_order."""

    @staticmethod
    def _peek_runtime(tmp_path: Path, payload: dict, *, with_state: bool = True):
        plan = empty_plan()
        plan["queue_order"] = payload.get("queue_order", [])
        plan["plan_start_scores"] = {"strict": 80.0}
        (tmp_path / "plan.json").write_text(json.dumps(plan))
        runtime = SimpleNamespace(
            force_rescan=False,
            state_path=tmp_path / "state.json",
        )
        if with_state:
            runtime.state = payload["state"]
        return runtime

    @staticmethod
    def _issue(**overrides) -> dict:
        issue = {
            "id": "unused::a",
            "detector": "unused",
            "status": "open",
            "file": "src/app.py",
            "tier": 1,
            "confidence": "high",
            "summary": "unused::a",
            "detail": {},
        }
        issue.update(overrides)
        return issue

    def test_queued_fixed_id_crosses_boundary(self, tmp_path: Path) -> None:
        issue = self._issue(status="fixed")
        runtime = self._peek_runtime(
            tmp_path,
            {"queue_order": ["unused::a"], "state": {"issues": {"unused::a": issue}}},
        )
        assert reconcile_mod.peek_scan_deferred(runtime) is False

    def test_queued_suppressed_id_crosses_boundary(self, tmp_path: Path) -> None:
        issue = self._issue(suppressed=True)
        runtime = self._peek_runtime(
            tmp_path,
            {"queue_order": ["unused::a"], "state": {"issues": {"unused::a": issue}}},
        )
        assert reconcile_mod.peek_scan_deferred(runtime) is False

    def test_queued_open_id_still_defers(self, tmp_path: Path) -> None:
        issue = self._issue()
        runtime = self._peek_runtime(
            tmp_path,
            {"queue_order": ["unused::a"], "state": {"issues": {"unused::a": issue}}},
        )
        assert reconcile_mod.peek_scan_deferred(runtime) is True

    def test_plan_read_failure_fails_closed_deferred(
        self, monkeypatch, tmp_path: Path
    ) -> None:
        def fail_load(_path):
            raise ValueError("synthetic unreadable plan")

        monkeypatch.setattr(reconcile_mod, "load_plan", fail_load)
        runtime = self._peek_runtime(
            tmp_path, {"queue_order": [], "state": {"issues": {}}}
        )
        assert reconcile_mod.peek_scan_deferred(runtime) is True

    def test_without_runtime_state_is_deferred_with_queued_work(
        self, tmp_path: Path
    ) -> None:
        """An unavailable state fails closed even with queued work listed."""
        runtime = self._peek_runtime(
            tmp_path, {"queue_order": ["unused::a"]}, with_state=False
        )
        assert reconcile_mod.peek_scan_deferred(runtime) is True

    def test_without_runtime_state_is_deferred_even_when_queue_empty(
        self, tmp_path: Path
    ) -> None:
        """An unavailable state cannot prove the boundary, even drained."""
        runtime = self._peek_runtime(
            tmp_path, {"queue_order": []}, with_state=False
        )
        assert reconcile_mod.peek_scan_deferred(runtime) is True

    def test_unreadable_sibling_holds_boundary_for_absent_queued_id(
        self, tmp_path: Path
    ) -> None:
        """An absent queued id beside an unreadable sibling stays deferred."""
        (tmp_path / "state-rust.json").write_text("not json", encoding="utf-8")
        runtime = self._peek_runtime(
            tmp_path,
            {"queue_order": ["unused::foreign"], "state": {"issues": {}}},
        )
        assert reconcile_mod.peek_scan_deferred(runtime) is True
