"""Direct tests for the shared reconcile pipeline and queue ownership rules.

Covers the gate matrix from centralize-postflight-pipeline.md:
- Boundary detection (fresh, mid-cycle, queue-clear)
- Phase isolation (promoted vs unpromoted clusters)
- Phantom resurrection / stuck queue guards
- Second reconcile is no-op (idempotency)
- Sentinel helper encapsulation
- workflow_injected_ids aggregation
"""

from __future__ import annotations

import copy

import pytest

from amussis.engine._plan.operations.cluster.auto import auto_cluster_issues
from amussis.engine._plan.schema.constants import (
    WORKFLOW_COMMUNICATE_SCORE_ID,
    WORKFLOW_CREATE_PLAN_ID,
    WORKFLOW_DEFERRED_DISPOSITION_ID,
    WORKFLOW_IMPORT_SCORES_ID,
    WORKFLOW_RUN_SCAN_ID,
)
from amussis.engine._plan.policy.stale import review_issue_snapshot_hash
from amussis.engine._plan.lifecycle.mode import (
    LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT,
    LIFECYCLE_PHASE_EXECUTE,
    LIFECYCLE_PHASE_REVIEW_INITIAL,
    LIFECYCLE_PHASE_REVIEW_POSTFLIGHT,
    LIFECYCLE_PHASE_SCAN,
    LIFECYCLE_PHASE_TRIAGE_POSTFLIGHT,
    LIFECYCLE_PHASE_WORKFLOW_POSTFLIGHT,
)
from amussis.engine._plan.schema import (
    empty_plan,
    executable_objective_ids,
    live_planned_queue_ids,
)
from amussis.engine._plan.sync import live_planned_queue_empty, reconcile_plan
from amussis.engine._plan.sync.reconcile import reconcile_plan_after_scan
from amussis.engine._plan.sync.pipeline import (
    ReconcileResult,
    _current_scores,
    _resolve_reconcile_display_phase,
)
from amussis.engine._plan.sync.workflow import clear_score_communicated_sentinel
from amussis.engine._work_queue.snapshot import build_queue_snapshot
from amussis.engine.work_queue import has_executable_objective_work, queue_boundary_ready


def _issue(issue_id: str, detector: str = "unused") -> dict:
    return {
        "id": issue_id,
        "detector": detector,
        "status": "open",
        "file": "src/app.py",
        "tier": 1,
        "confidence": "high",
        "summary": issue_id,
        "detail": {},
    }


def _stale_subjective_state() -> dict:
    return {
        "issues": {},
        "scan_count": 5,
        "dimension_scores": {
            "Naming quality": {
                "score": 70.0,
                "strict": 70.0,
                "failing": 1,
                "checks": 1,
                "detectors": {
                    "subjective_assessment": {"dimension_key": "naming_quality"},
                },
            },
        },
        "subjective_assessments": {
            "naming_quality": {
                "score": 70.0,
                "needs_review_refresh": True,
            },
        },
    }


def _review_issue_state(*issue_ids: str) -> dict:
    issues = {issue_id: _issue(issue_id, detector="review") for issue_id in issue_ids}
    return {"issues": issues, "work_items": dict(issues), "scan_count": 5}


def test_live_planned_queue_empty_uses_queue_order_only() -> None:
    """Overrides/clusters in plan do NOT expand the live queue."""
    plan = empty_plan()
    plan["clusters"] = {
        "manual/review": {
            "name": "manual/review",
            "issue_ids": ["unused::a"],
            "execution_status": "active",
        }
    }
    plan["overrides"] = {
        "unused::a": {
            "issue_id": "unused::a",
            "cluster": "manual/review",
        }
    }

    assert live_planned_queue_empty(plan) is True


def test_live_planned_queue_not_empty_with_substantive_item() -> None:
    plan = empty_plan()
    plan["queue_order"] = ["unused::a"]

    assert live_planned_queue_empty(plan) is False


def test_live_planned_queue_empty_ignores_synthetic_items() -> None:
    plan = empty_plan()
    plan["queue_order"] = [
        "workflow::communicate-score",
        "subjective::naming",
        "triage::stage-1",
    ]

    assert live_planned_queue_empty(plan) is True


@pytest.mark.parametrize(
    "synthetic_id",
    ["workflow::create-plan", "triage::observe", "subjective::design_coherence", "strategy::review-refresh"],
)
def test_executable_objective_ids_not_gated_by_synthetic_only_queue(
    synthetic_id: str,
) -> None:
    """Synthetic meta-items never gate objective findings out of execution.

    Regression: a queue holding ONLY a workflow/triage synthetic used to
    return ``set()``, making every objective finding invisible to ``next``
    until the synthetic left the queue. Synthetic items are planning
    steps, not execution ownership, so they must not flip execution into
    queue-only mode.
    """
    plan = empty_plan()
    plan["queue_order"] = [synthetic_id]
    objective_ids = {"smells::src/a.py::complexity", "unused::src/b.py::symbol"}

    assert executable_objective_ids(objective_ids, plan) == objective_ids


def test_executable_objective_ids_judgment_reachable_when_trivia_queued() -> None:
    """Judgment findings stay executable when only trivia is queued.

    Auto-clustering/promotion queues non-judgment trivia (satd here);
    judgment detectors (smells: ``needs_judgment``) never enter
    ``queue_order`` that way, so queue-gating them out made the eval()
    smell unreachable while satd was served. Non-judgment objectives
    that are not queued stay gated — queue ownership still holds for
    deliberately removed items.
    """
    plan = empty_plan()
    plan["queue_order"] = ["workflow::create-plan", "satd::src/trivia.py"]
    objective_ids = {
        "satd::src/trivia.py",
        "smells::src/app.py::eval_exec",
        "unused::src/b.py::symbol",
    }

    assert executable_objective_ids(objective_ids, plan) == {
        "satd::src/trivia.py",
        "smells::src/app.py::eval_exec",
    }


def test_executable_objective_ids_judgment_reachable_when_only_review_queued() -> None:
    """A review-only queue does not hide judgment objective findings."""
    plan = empty_plan()
    plan["queue_order"] = ["review::rev"]
    objective_ids = {"smells::src/app.py::eval_exec", "unused::src/b.py::symbol"}

    assert executable_objective_ids(objective_ids, plan) == {
        "smells::src/app.py::eval_exec"
    }


def test_executable_objective_ids_queued_synthetic_prefixed_objective_counts() -> None:
    """A queued strategy:: objective is real queued work, not a gate item.

    Regression: filtering every synthetic prefix out of the queued set
    dropped queued ``strategy::`` assessment objectives (detector
    ``strategy`` has no registry entry, so judgment derivation also
    misses them). Queued objectives are the queue∩objectives
    intersection regardless of prefix; synthetic exclusion applies
    only to the substantive-work gate. Unqueued non-judgment work
    stays gated.
    """
    plan = empty_plan()
    plan["queue_order"] = ["triage::observe", "strategy::.::structure_cycle"]
    objective_ids = {"strategy::.::structure_cycle", "unused::src/b.py::symbol"}

    assert executable_objective_ids(objective_ids, plan) == {
        "strategy::.::structure_cycle"
    }


def test_executable_objective_ids_unservable_queued_id_is_not_ownership() -> None:
    """A queued id the caller knows is suppressed must not gate objectives.

    Suppressed findings stay ``open`` and stay in ``queue_order``
    (reconcile treats open as alive), but ``build_issue_items`` skips
    them. Counting that entry as substantive ownership flipped the gate
    to queue-only mode with an empty executable set: phase scan,
    ``workflow::run-scan`` as the only execution item, and the open
    exports finding hidden in backlog; ``next`` then advised a scan
    that could not repair the queue. Entries the caller cannot prove
    unservable keep gating (see the stale-plan contract).
    """
    plan = empty_plan()
    plan["queue_order"] = ["unused::a.py::old"]
    objective_ids = {"exports::b.py::new_public_api"}

    assert executable_objective_ids(
        objective_ids, plan, suppressed_ids={"unused::a.py::old"}
    ) == objective_ids


def test_executable_objective_ids_suppressed_queued_objective_is_not_served() -> None:
    """A suppressed queued objective is not queue ownership.

    ``queued_objective_ids`` intersected the queue with every objective ID
    and only then ignored suppression, so a suppressed entry that was
    itself an objective came back as executable while ``build_issue_items``
    refused to serve it. Subtracting the caller's suppressed set keeps the
    intersection honest without touching stale or sibling-owned entries.
    """
    plan = empty_plan()
    plan["queue_order"] = ["unused::a.py::old", "satd::c.py::todo"]
    objective_ids = {
        "unused::a.py::old",
        "satd::c.py::todo",
        "exports::b.py::new_public_api",
    }

    result = executable_objective_ids(
        objective_ids, plan, suppressed_ids={"unused::a.py::old"}
    )

    assert result == {"satd::c.py::todo"}


def test_suppressed_queued_id_does_not_hide_open_objective_from_next() -> None:
    """End-to-end probe: a suppressed queue entry cannot own the phase.

    The suppressed record stays open in state, so the raw queue is
    non-empty, but nothing can serve it. The snapshot must fall back to
    the open exports objective instead of deriving a scan phase whose
    only item is ``workflow::run-scan``.
    """
    suppressed_id = "unused::a.py::old"
    exports_id = "exports::b.py::new_public_api"
    state = {
        "work_items": {
            suppressed_id: {
                "id": suppressed_id,
                "detector": "unused",
                "status": "open",
                "file": "a.py",
                "tier": 3,
                "confidence": "high",
                "summary": suppressed_id,
                "detail": {},
                "suppressed": True,
            },
            exports_id: {
                "id": exports_id,
                "detector": "exports",
                "status": "open",
                "file": "b.py",
                "tier": 3,
                "confidence": "high",
                "summary": exports_id,
                "detail": {},
            },
        },
        "scan_count": 1,
    }
    plan = empty_plan()
    plan["queue_order"] = [suppressed_id]
    plan["refresh_state"] = {"lifecycle_phase": "execute"}

    snapshot = build_queue_snapshot(state, plan=plan)

    assert snapshot.phase == LIFECYCLE_PHASE_EXECUTE
    assert [item["id"] for item in snapshot.execution_items] == [exports_id]


def test_reconcile_detaches_suppressed_ids_from_action_references() -> None:
    """A suppressed finding cannot own queue, promotion or cluster slots.

    Suppression is reversible, so reconcile only strips the action
    references: no superseded tombstone and no skipped entry is written,
    and the issue stays re-queueable after a later unsuppression.
    """
    suppressed_id = "unused::a.py::old"
    state = {
        "work_items": {
            suppressed_id: {
                "id": suppressed_id,
                "detector": "unused",
                "status": "open",
                "file": "a.py",
                "tier": 3,
                "confidence": "high",
                "summary": suppressed_id,
                "detail": {},
                "suppressed": True,
            }
        },
        "scan_count": 1,
    }
    plan = empty_plan()
    plan["queue_order"] = [suppressed_id]
    plan["promoted_ids"] = [suppressed_id]
    plan["clusters"] = {
        "manual/stale": {"name": "manual/stale", "issue_ids": [suppressed_id]}
    }
    plan["overrides"] = {
        suppressed_id: {"issue_id": suppressed_id, "cluster": "manual/stale"}
    }

    result = reconcile_plan_after_scan(plan, state)

    assert suppressed_id not in plan["queue_order"]
    assert suppressed_id not in plan["promoted_ids"]
    assert plan["clusters"]["manual/stale"]["issue_ids"] == []
    assert suppressed_id not in plan["superseded"]
    assert suppressed_id not in plan["skipped"]
    assert result.changes >= 1
    detach_log = [
        entry
        for entry in plan["execution_log"]
        if entry["action"] == "cluster_remove"
        and entry["cluster_name"] == "manual/stale"
    ]
    assert detach_log
    assert detach_log[-1]["detail"]["reason"] == "suppressed finding"


def test_reconcile_tombstones_closed_suppressed_action_references() -> None:
    """Closed suppressed references keep their superseded audit tombstone."""
    suppressed_id = "unused::a.py::old"
    state = {
        "work_items": {
            suppressed_id: {
                "id": suppressed_id,
                "detector": "unused",
                "status": "fixed",
                "file": "a.py",
                "tier": 3,
                "confidence": "high",
                "summary": suppressed_id,
                "detail": {},
                "suppressed": True,
            }
        },
        "scan_count": 1,
    }
    plan = empty_plan()
    plan["queue_order"] = [suppressed_id]
    plan["promoted_ids"] = [suppressed_id]
    plan["clusters"] = {
        "manual/stale": {"name": "manual/stale", "issue_ids": [suppressed_id]}
    }

    result = reconcile_plan_after_scan(plan, state)

    assert suppressed_id not in plan["queue_order"]
    assert suppressed_id not in plan["promoted_ids"]
    assert plan["clusters"]["manual/stale"]["issue_ids"] == []
    assert plan["superseded"][suppressed_id]["status"] == "superseded"
    assert suppressed_id in result.superseded
    assert suppressed_id not in plan["skipped"]


def test_live_planned_queue_empty_ignores_skipped_items() -> None:
    plan = empty_plan()
    plan["queue_order"] = ["unused::a"]
    plan["skipped"] = {"unused::a": {"reason": "manual"}}

    assert live_planned_queue_empty(plan) is True

def test_live_planned_queue_empty_ignores_empty_string_entry() -> None:
    """An empty-string ``queue_order`` entry is not live work.

    Pins the divergence with ``live_planned_queue_ids`` (which filters falsy
    IDs): the two predicates over ``queue_order`` must agree, or a single
    ``""`` entry freezes boundary reconcile forever.
    """
    plan = empty_plan()
    plan["queue_order"] = [""]

    assert live_planned_queue_empty(plan) is True
    assert live_planned_queue_ids(plan) == set()

def test_reconcile_plan_noops_when_live_queue_not_empty() -> None:
    """Mid-cycle objective work skips heavy sync but lifecycle still resolves."""
    state = {"issues": {"unused::a": _issue("unused::a")}}
    plan = empty_plan()
    plan["queue_order"] = ["unused::a"]
    plan["plan_start_scores"] = {"strict": 80.0}

    result = reconcile_plan(plan, state, target_strict=95.0)

    assert result.dirty is True
    assert result.workflow_injected_ids == []
    assert plan["queue_order"] == ["unused::a"]
    assert result.auto_cluster_changes == 0
    assert result.lifecycle_phase == LIFECYCLE_PHASE_EXECUTE
    assert result.lifecycle_phase_changed is True

def test_reconcile_plan_imported_review_ids_unlock_boundary_injection() -> None:
    """Just-imported review ids must not starve the boundary block.

    Import appends the review id to a boundary-ready queue *before*
    reconcile runs.  Naming it via ``imported_review_ids`` keeps that
    append from (a) closing the ``live_planned_queue_empty`` gate and
    (b) collapsing the plan-aware objective-backlog policy to zero, so
    ``workflow::create-plan`` front-loads and triage stages inject here
    instead of after the review id drains as execution work.  The same
    queue shape without the import marker keeps the legacy mid-cycle
    behavior (covered by ``test_reconcile_plan_noops_...`` above).
    """
    issues = {
        "review::probe-1": _issue("review::probe-1", detector="review"),
        "unused::obj-1": _issue("unused::obj-1"),
    }
    state = {
        "issues": issues,
        "work_items": dict(issues),
        "scan_count": 5,
        "scan_path": "src",
        "dimension_scores": {},
        "subjective_assessments": {},
    }
    plan = empty_plan()
    plan["queue_order"] = ["review::probe-1"]

    result = reconcile_plan(
        plan,
        state,
        target_strict=95.0,
        imported_review_ids=("review::probe-1",),
    )

    assert result.workflow_injected_ids == [WORKFLOW_CREATE_PLAN_ID]
    assert result.triage is not None
    assert result.triage.injected
    assert plan["queue_order"].index(WORKFLOW_CREATE_PLAN_ID) < plan["queue_order"].index(
        "review::probe-1"
    )
    assert result.lifecycle_phase == LIFECYCLE_PHASE_WORKFLOW_POSTFLIGHT
    snapshot = build_queue_snapshot(state, plan=plan)
    assert [item["id"] for item in snapshot.execution_items] == [
        WORKFLOW_CREATE_PLAN_ID
    ]


def test_phase_resolves_to_assessment_when_stale_injected_mid_cycle() -> None:
    state = {
        "issues": {"unused::a": _issue("unused::a")},
        "scan_count": 5,
        "dimension_scores": {
            "Naming quality": {
                "score": 70.0,
                "strict": 70.0,
                "failing": 1,
                "checks": 1,
                "detectors": {
                    "subjective_assessment": {"dimension_key": "naming_quality"},
                },
            },
        },
        "subjective_assessments": {
            "naming_quality": {
                "score": 70.0,
                "needs_review_refresh": True,
            },
        },
    }
    plan = empty_plan()
    plan["queue_order"] = ["unused::a"]
    plan["plan_start_scores"] = {"strict": 80.0}

    result = reconcile_plan(plan, state, target_strict=95.0)

    assert plan["queue_order"] == ["unused::a"]
    assert "subjective::naming_quality" not in plan["queue_order"]
    assert result.subjective is not None
    assert result.lifecycle_phase == LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT
    assert result.lifecycle_phase_changed is True


def _persisted_execute_board_with_stale_residue() -> tuple[dict, dict]:
    state = _stale_subjective_state()
    state["issues"] = {
        "review::a": _issue("review::a", detector="review"),
    }

    plan = empty_plan()
    plan["queue_order"] = [
        "subjective::naming_quality",
        "strategy::legacy-narrative",
        "review::a",
        "review::stale",
    ]
    plan["promoted_ids"] = ["review::stale"]
    plan["plan_start_scores"] = {"strict": 80.0}
    plan["refresh_state"] = {
        "lifecycle_phase": "execute",
        "_subjective_migration_pruned": True,
    }
    plan["epic_triage_meta"] = {
        "triaged_ids": ["review::a"],
        "issue_snapshot_hash": "stable",
    }
    plan["clusters"] = {
        "historic-review": {
            "name": "historic-review",
            "issue_ids": [
                "strategy::legacy-narrative",
                "review::stale",
            ],
            "execution_status": "done",
        }
    }
    return plan, state


def test_persisted_execute_board_survives_stale_queue_residue() -> None:
    plan, state = _persisted_execute_board_with_stale_residue()

    # Single-state callers must supply the cross-language id union;
    # without it, absent-from-state ids fail closed (kept) instead of
    # pruning as stale.
    result = reconcile_plan(plan, state, target_strict=95.0, known_ids=set())
    snapshot = build_queue_snapshot(state, plan=plan)

    assert result.subjective is None
    assert result.lifecycle_phase == LIFECYCLE_PHASE_EXECUTE
    assert result.lifecycle_phase_changed is False
    assert result.queue_entries_pruned == [
        "strategy::legacy-narrative",
        "review::stale",
    ]
    assert result.phase_cleanup_pruned == []
    assert plan["queue_order"] == ["review::a"]
    assert plan["promoted_ids"] == []
    assert plan["clusters"]["historic-review"]["issue_ids"] == [
        "strategy::legacy-narrative",
        "review::stale",
    ]
    assert snapshot.phase == LIFECYCLE_PHASE_EXECUTE
    assert [item["id"] for item in snapshot.execution_items] == ["review::a"]


def test_force_rescan_bypasses_persisted_execute_board() -> None:
    plan, state = _persisted_execute_board_with_stale_residue()

    result = reconcile_plan(plan, state, target_strict=95.0, force_rescan=True)
    snapshot = build_queue_snapshot(state, plan=plan)

    assert result.subjective is not None
    assert result.lifecycle_phase == LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT
    assert plan["refresh_state"]["lifecycle_phase"] == "plan"
    assert snapshot.phase == LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT


def test_fixed_review_queue_entry_does_not_hold_execute_mode() -> None:
    plan = empty_plan()
    plan["queue_order"] = ["review::fixed"]
    plan["refresh_state"] = {
        "lifecycle_phase": "execute",
        "_subjective_migration_pruned": True,
    }
    state = _stale_subjective_state()

    result = reconcile_plan(plan, state, target_strict=95.0, known_ids=set())

    assert result.queue_entries_pruned == ["review::fixed"]
    assert result.lifecycle_phase == LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT
    assert plan["refresh_state"]["lifecycle_phase"] == "plan"


def test_reconcile_plan_second_call_is_noop() -> None:
    """Idempotency: calling reconcile_plan twice at the same boundary
    produces no additional mutations."""
    state = {"issues": {}}
    plan = empty_plan()

    reconcile_plan(plan, state, target_strict=95.0)
    queue_after_first = list(plan.get("queue_order", []))
    log_after_first = list(plan.get("log", []))

    result2 = reconcile_plan(plan, state, target_strict=95.0)

    assert plan.get("queue_order", []) == queue_after_first
    assert len(plan.get("log", [])) == len(log_after_first)
    assert result2.auto_cluster_changes == 0
    assert result2.workflow_injected_ids == []


def test_reconcile_plan_holds_workflow_until_current_scan_subjective_review_completes() -> (
    None
):
    """Postflight review must run before score checkpointing and create-plan."""
    state = {
        "issues": {"unused::a": _issue("unused::a")},
        "scan_count": 19,
        "dimension_scores": {
            "Naming quality": {
                "score": 82.0,
                "strict": 82.0,
                "failing": 0,
                "checks": 1,
                "detectors": {
                    "subjective_assessment": {"dimension_key": "naming_quality"},
                },
            }
        },
        "subjective_assessments": {
            "naming_quality": {"score": 82.0, "placeholder": False}
        },
    }
    plan = empty_plan()
    plan["refresh_state"] = {"postflight_scan_completed_at_scan_count": 19}

    result = reconcile_plan(plan, state, target_strict=95.0)

    assert "subjective::naming_quality" not in plan["queue_order"]
    assert WORKFLOW_COMMUNICATE_SCORE_ID not in plan["queue_order"]
    assert WORKFLOW_CREATE_PLAN_ID not in plan["queue_order"]
    assert result.workflow_injected_ids == []

    state["subjective_assessments"]["naming_quality"]["needs_review_refresh"] = False
    plan["refresh_state"]["subjective_review_completed_at_scan_count"] = 19

    result = reconcile_plan(plan, state, target_strict=95.0)

    assert WORKFLOW_CREATE_PLAN_ID in plan["queue_order"]
    assert WORKFLOW_COMMUNICATE_SCORE_ID not in plan["queue_order"]
    assert result.communicate_score is not None
    assert result.communicate_score.auto_resolved == [WORKFLOW_COMMUNICATE_SCORE_ID]
    assert result.workflow_injected_ids == [WORKFLOW_CREATE_PLAN_ID]
    assert plan["previous_plan_start_scores"] == {}


def test_stale_subjective_phase_beats_queued_workflow() -> None:
    state = _stale_subjective_state()
    plan = empty_plan()
    plan["queue_order"] = [WORKFLOW_COMMUNICATE_SCORE_ID]
    plan["previous_plan_start_scores"] = {"strict": 80.0}

    result = reconcile_plan(plan, state, target_strict=95.0)
    snapshot = build_queue_snapshot(state, plan=plan)

    assert result.lifecycle_phase == LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT
    assert snapshot.phase == LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT
    assert WORKFLOW_COMMUNICATE_SCORE_ID in plan["queue_order"]
    assert [item["id"] for item in snapshot.execution_items] == [
        "subjective_review::.::naming_quality",
    ]


def test_stale_subjective_phase_beats_queued_triage() -> None:
    state = _stale_subjective_state()
    plan = empty_plan()
    plan["queue_order"] = ["triage::observe"]

    result = reconcile_plan(plan, state, target_strict=95.0)
    snapshot = build_queue_snapshot(state, plan=plan)

    assert result.lifecycle_phase == LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT
    assert snapshot.phase == LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT
    assert "triage::observe" in plan["queue_order"]
    assert [item["id"] for item in snapshot.execution_items] == [
        "subjective_review::.::naming_quality",
    ]


def test_assessment_phase_stays_ahead_of_import_scores() -> None:
    state = _stale_subjective_state()
    plan = empty_plan()
    plan["queue_order"] = [WORKFLOW_IMPORT_SCORES_ID]

    result = reconcile_plan(plan, state, target_strict=95.0)

    assert result.lifecycle_phase == LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT
    assert WORKFLOW_IMPORT_SCORES_ID in plan["queue_order"]


@pytest.mark.parametrize(
    "workflow_id",
    [WORKFLOW_RUN_SCAN_ID, WORKFLOW_DEFERRED_DISPOSITION_ID],
)
def test_scan_phase_workflow_ids_resolve_to_scan(workflow_id: str) -> None:
    plan = empty_plan()
    plan["queue_order"] = [workflow_id]
    plan["plan_start_scores"] = {"strict": 80.0}

    result = reconcile_plan(
        plan, {"issues": {}, "work_items": {}, "scan_count": 1}, target_strict=95.0
    )

    assert result.lifecycle_phase == LIFECYCLE_PHASE_SCAN


def test_open_review_findings_do_not_override_objective_execution_phase() -> None:
    state = {
        "issues": {
            "unused::obj": _issue("unused::obj"),
            "review::rev": _issue("review::rev", detector="review"),
        },
        "work_items": {
            "unused::obj": _issue("unused::obj"),
            "review::rev": _issue("review::rev", detector="review"),
        },
        "scan_count": 5,
    }
    plan = empty_plan()
    plan["queue_order"] = ["unused::obj"]
    plan["plan_start_scores"] = {"strict": 80.0}

    result = reconcile_plan(plan, state, target_strict=95.0)

    assert result.lifecycle_phase == LIFECYCLE_PHASE_EXECUTE


def test_pipeline_review_signal_falls_back_without_objective_work() -> None:
    state = _review_issue_state("review::rev")
    plan = empty_plan()
    plan["plan_start_scores"] = {"strict": 80.0}

    phase = _resolve_reconcile_display_phase(
        plan,
        state,
        result=ReconcileResult(),
        policy=None,
    )

    assert phase == LIFECYCLE_PHASE_REVIEW_POSTFLIGHT


def _unassessed_request(issue_id: str = "subjective_review::.::naming_quality") -> dict:
    return {
        "id": issue_id,
        "detector": "subjective_review",
        "status": "open",
        "file": ".",
        "tier": 4,
        "confidence": "low",
        "summary": issue_id,
        "detail": {"dimension": "naming_quality", "reason": "unassessed"},
    }


def test_pipeline_fallback_scan_runs_on_reset_boundary_without_unscored() -> None:
    """A reset boundary with no unscored dimensions still scans state.

    The persisted-request scan must fire whenever no dimension is
    unscored — including when ``plan_start_scores`` carries the reset
    sentinel (fresh boundary) — so a persisted unassessed request
    resolves to the initial-review phase. Regression pin for guard
    simplification: ``if not fresh_boundary`` skipped this scan and
    resolved to scan. Both derivations share the subjective-item
    builder, so the snapshot agrees on this raw state too.
    """
    request = _unassessed_request()
    state = {
        "issues": {request["id"]: request},
        "work_items": {request["id"]: dict(request)},
        "scan_count": 5,
    }
    plan = empty_plan()
    plan["plan_start_scores"] = {"strict": 80.0, "reset": True}
    plan["queue_order"] = []

    phase = _resolve_reconcile_display_phase(
        plan,
        state,
        result=ReconcileResult(),
        policy=None,
    )
    snapshot = build_queue_snapshot(state, plan=plan)

    assert phase == LIFECYCLE_PHASE_REVIEW_INITIAL
    assert snapshot.phase == LIFECYCLE_PHASE_REVIEW_INITIAL


@pytest.mark.parametrize(
    "dimension_scores",
    [
        # The queued dimension has no scores entry at all (never
        # assessed): the persisted request alone marks initial review.
        {},
        # The queued dimension is unscored (placeholder entry).
        {
            "Naming quality": {
                "score": 0.0,
                "strict": 0.0,
                "failing": 0,
                "checks": 0,
                "detectors": {
                    "subjective_assessment": {
                        "dimension_key": "naming_quality",
                        "placeholder": True,
                    },
                },
            }
        },
    ],
)
def test_queued_assessment_request_phases_agree(dimension_scores) -> None:
    """Queued persisted request + unscored dimension: one initial review.

    The pipeline used to derive ``review_initial`` from a policy proxy
    (unscored ids, then a persisted-request fallback) while the
    snapshot derived ``assessment`` for the same queued request under
    a full profile. Both now read the snapshot's initial lane through
    the shared builder, so the persisted phases agree.
    """
    request = _unassessed_request()
    plan = empty_plan()
    plan["queue_order"] = [request["id"]]
    plan["plan_start_scores"] = {"strict": 80.0}
    state = {
        "issues": {request["id"]: request},
        "work_items": {request["id"]: dict(request)},
        "scan_count": 5,
        "dimension_scores": dimension_scores,
        "scan_metadata": {"python": {"scan_profile": "full"}},
    }

    snapshot = build_queue_snapshot(
        copy.deepcopy(state), plan=copy.deepcopy(plan)
    )
    result = reconcile_plan(plan, state, target_strict=95.0)

    assert result.lifecycle_phase == LIFECYCLE_PHASE_REVIEW_INITIAL
    assert snapshot.phase == LIFECYCLE_PHASE_REVIEW_INITIAL
    assert request["id"] in {item["id"] for item in snapshot.execution_items}


@pytest.mark.parametrize(
    ("reason", "dimension_scores", "skipped"),
    [
        # Skipped persisted request: the builder drops it from the
        # initial lane, but the snapshot still serves it postflight.
        ("unassessed", {}, True),
        # Skipped request alongside an unscored placeholder dimension.
        (
            "unassessed",
            {
                "Naming quality": {
                    "score": 0.0,
                    "strict": 0.0,
                    "failing": 0,
                    "checks": 0,
                    "detectors": {
                        "subjective_assessment": {
                            "dimension_key": "naming_quality",
                            "placeholder": True,
                        },
                    },
                }
            },
            True,
        ),
        # Stale-reason persisted request with no dimension scores:
        # postflight-only in both derivations.
        ("stale", {}, False),
    ],
)
def test_queued_persisted_request_postflight_phases_agree(
    reason, dimension_scores, skipped
) -> None:
    """Persisted requests outside the initial lane agree on assessment.

    The snapshot serves persisted open requests in its postflight lane
    even when the builder drops them (skipped) or never marks them
    initial (stale reason, no scores). The pipeline mirrors that lane
    instead of falling through to scan on policy stale/under alone.
    """
    request = _unassessed_request()
    request["detail"] = {"dimension": "naming_quality", "reason": reason}
    plan = empty_plan()
    plan["queue_order"] = [request["id"]]
    plan["plan_start_scores"] = {"strict": 80.0}
    if skipped:
        plan["skipped"] = {
            request["id"]: {
                "issue_id": request["id"],
                "kind": "temporary",
                "skipped_at_scan": 1,
            }
        }
    state = {
        "issues": {request["id"]: request},
        "work_items": {request["id"]: dict(request)},
        "scan_count": 5,
        "dimension_scores": dimension_scores,
        "scan_metadata": {"python": {"scan_profile": "full"}},
    }

    snapshot = build_queue_snapshot(
        copy.deepcopy(state), plan=copy.deepcopy(plan)
    )
    result = reconcile_plan(plan, state, target_strict=95.0)

    assert result.lifecycle_phase == LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT
    assert snapshot.phase == LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT


@pytest.mark.parametrize(
    ("build_case", "expected_phase"),
    [
        (
            lambda: (empty_plan(), {"issues": {}, "work_items": {}, "scan_count": 1}),
            LIFECYCLE_PHASE_SCAN,
        ),
        (
            lambda: (
                {**empty_plan(), "queue_order": [""]},
                {"issues": {}, "work_items": {}, "scan_count": 1},
            ),
            LIFECYCLE_PHASE_SCAN,
        ),
        (
            lambda: (
                {"queue_order": ["unused::a"], "plan_start_scores": {"strict": 80.0}},
                {"issues": {"unused::a": _issue("unused::a")}},
            ),
            LIFECYCLE_PHASE_EXECUTE,
        ),
        (
            lambda: (
                {
                    "queue_order": ["unused::a"],
                    "plan_start_scores": {"strict": 80.0},
                },
                {
                    **_stale_subjective_state(),
                    "issues": {"unused::a": _issue("unused::a")},
                },
            ),
            LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT,
        ),
        (
            lambda: (
                {
                    "queue_order": [WORKFLOW_CREATE_PLAN_ID],
                    "refresh_state": {"lifecycle_phase": "plan"},
                },
                {"issues": {}, "work_items": {}, "scan_count": 19},
            ),
            LIFECYCLE_PHASE_WORKFLOW_POSTFLIGHT,
        ),
        (
            lambda: (
                {
                    "queue_order": ["triage::observe"],
                    "refresh_state": {"lifecycle_phase": "plan"},
                },
                _review_issue_state("review::a"),
            ),
            LIFECYCLE_PHASE_TRIAGE_POSTFLIGHT,
        ),
        (
            lambda: (
                {
                    "queue_order": [],
                    "refresh_state": {"lifecycle_phase": "plan"},
                    "epic_triage_meta": {
                        "last_completed_at": "2026-03-23T00:00:00Z",
                        "triaged_ids": ["review::a"],
                        "issue_snapshot_hash": review_issue_snapshot_hash(
                            _review_issue_state("review::a")
                        ),
                    },
                },
                _review_issue_state("review::a"),
            ),
            LIFECYCLE_PHASE_REVIEW_POSTFLIGHT,
        ),
        (
            # Fallback path: no unscored dimension for the visibility
            # policy (the scored dimension sits below target), but a
            # persisted unassessed request is the only trace of owed
            # initial review. Both derivations must agree the initial
            # review owns the phase, queued or not.
            lambda: (
                {
                    "queue_order": [],
                    "plan_start_scores": {"strict": 80.0},
                },
                {
                    "issues": {
                        "subjective_review::.::naming_quality": _unassessed_request(),
                    },
                    "work_items": {
                        "subjective_review::.::naming_quality": _unassessed_request(),
                    },
                    "scan_count": 5,
                    "dimension_scores": {
                        "Naming quality": {
                            "score": 70.0,
                            "strict": 70.0,
                            "failing": 1,
                            "checks": 1,
                            "detectors": {
                                "subjective_assessment": {
                                    "dimension_key": "naming_quality"
                                },
                            },
                        },
                    },
                },
            ),
            LIFECYCLE_PHASE_REVIEW_INITIAL,
        ),
        (
            # Persisted request outside the scan path must not manufacture
            # initial review; both derivations stay path-scoped.
            lambda: (
                {
                    "queue_order": [],
                    "plan_start_scores": {"strict": 80.0},
                },
                {
                    "issues": {
                        "subjective_review::src/app.py::changed": {
                            **_unassessed_request(
                                "subjective_review::src/app.py::changed"
                            ),
                            "file": "src/app.py",
                        },
                    },
                    "work_items": {
                        "subjective_review::src/app.py::changed": {
                            **_unassessed_request(
                                "subjective_review::src/app.py::changed"
                            ),
                            "file": "src/app.py",
                        },
                    },
                    "scan_count": 5,
                    "scan_path": "src/sub",
                },
            ),
            LIFECYCLE_PHASE_SCAN,
        ),
        (
            # Queued but suppressed: alive in state, never served.
            lambda: (
                {
                    "queue_order": ["unused::a"],
                    "plan_start_scores": {"strict": 80.0},
                },
                {
                    "issues": {
                        "unused::a": {**_issue("unused::a"), "suppressed": True},
                    },
                },
            ),
            LIFECYCLE_PHASE_SCAN,
        ),
        (
            # Queued but outside the state's scan path: the snapshot
            # universe is path-scoped, so the queued id is unserved.
            lambda: (
                {
                    "queue_order": ["unused::a"],
                    "plan_start_scores": {"strict": 80.0},
                },
                {
                    "issues": {
                        "unused::a": {**_issue("unused::a"), "file": "other/b.py"},
                    },
                    "scan_path": "src",
                },
            ),
            LIFECYCLE_PHASE_SCAN,
        ),
    ],
)
def test_phase_derivation_equivalence_matrix(build_case, expected_phase) -> None:
    plan, state = build_case()

    result = reconcile_plan(plan, state, target_strict=95.0)
    snapshot = build_queue_snapshot(state, plan=plan)

    assert result.lifecycle_phase == expected_phase
    assert snapshot.phase == expected_phase


@pytest.mark.parametrize("status", ["fixed", "wontfix", "false_positive"])
def test_queued_closed_id_does_not_hold_execute_phase(status: str) -> None:
    """A queued id the snapshot cannot serve must not persist execute.

    Queue membership alone made the pipeline derive execute for closed
    state records while the snapshot derived scan for the same plan.
    """
    issue = _issue("unused::a")
    issue["status"] = status
    plan = empty_plan()
    plan["queue_order"] = ["unused::a"]
    plan["plan_start_scores"] = {"strict": 80.0}
    state = {"issues": {"unused::a": issue}}

    result = reconcile_plan(plan, state, target_strict=95.0)
    snapshot = build_queue_snapshot(state, plan=plan)

    assert result.lifecycle_phase == LIFECYCLE_PHASE_SCAN
    assert plan["refresh_state"]["lifecycle_phase"] == "plan"
    assert snapshot.phase == LIFECYCLE_PHASE_SCAN


def test_queued_suppressed_open_id_does_not_hold_execute_phase() -> None:
    issue = _issue("unused::a")
    issue["suppressed"] = True
    plan = empty_plan()
    plan["queue_order"] = ["unused::a"]
    plan["plan_start_scores"] = {"strict": 80.0}
    state = {"issues": {"unused::a": issue}}

    result = reconcile_plan(plan, state, target_strict=95.0)
    snapshot = build_queue_snapshot(state, plan=plan)

    assert result.lifecycle_phase == LIFECYCLE_PHASE_SCAN
    assert snapshot.phase == LIFECYCLE_PHASE_SCAN


def test_queued_absent_id_does_not_hold_execute_phase() -> None:
    plan = empty_plan()
    plan["queue_order"] = ["unused::ghost"]
    plan["plan_start_scores"] = {"strict": 80.0}
    state: dict = {"issues": {}}

    result = reconcile_plan(plan, state, target_strict=95.0)
    snapshot = build_queue_snapshot(state, plan=plan)

    assert result.lifecycle_phase == LIFECYCLE_PHASE_SCAN
    assert snapshot.phase == LIFECYCLE_PHASE_SCAN


def test_mixed_queued_closed_and_open_ids_stay_execute() -> None:
    """Live queued work still owns execute alongside a closed queue entry."""
    closed = _issue("unused::a")
    closed["status"] = "fixed"
    plan = empty_plan()
    plan["queue_order"] = ["unused::a", "unused::b"]
    plan["plan_start_scores"] = {"strict": 80.0}
    state = {
        "issues": {
            "unused::a": closed,
            "unused::b": _issue("unused::b"),
        }
    }

    result = reconcile_plan(plan, state, target_strict=95.0)
    snapshot = build_queue_snapshot(state, plan=plan)

    assert result.lifecycle_phase == LIFECYCLE_PHASE_EXECUTE
    assert snapshot.phase == LIFECYCLE_PHASE_EXECUTE
    assert [item["id"] for item in snapshot.execution_items] == ["unused::b"]


def _queued_plan(issue_id: str):
    plan = empty_plan()
    plan["queue_order"] = [issue_id]
    plan["plan_start_scores"] = {"strict": 80.0}
    return plan


@pytest.mark.parametrize(
    "mutate",
    [
        lambda iss: iss.update(status="fixed"),
        lambda iss: iss.update(status="wontfix"),
        lambda iss: iss.update(suppressed=True),
    ],
)
def test_boundary_ready_when_only_queued_id_is_unserved(mutate) -> None:
    """Unserved queued ids must not defer the boundary forever.

    Structural supersession prunes closed ids, but suppressed-open ids
    survive it; plan-only emptiness would defer every later scan.
    """
    issue = _issue("unused::a")
    mutate(issue)
    state = {"issues": {"unused::a": issue}}

    assert queue_boundary_ready(state, _queued_plan("unused::a")) is True


def test_boundary_not_ready_while_queued_work_is_served() -> None:
    state = {"issues": {"unused::a": _issue("unused::a")}}

    assert queue_boundary_ready(state, _queued_plan("unused::a")) is False


def test_boundary_ready_when_queued_id_outside_scan_path() -> None:
    issue = _issue("unused::a")
    issue["file"] = "other/b.py"
    state = {"issues": {"unused::a": issue}, "scan_path": "src"}

    assert queue_boundary_ready(state, _queued_plan("unused::a")) is True


def test_boundary_not_ready_for_foreign_or_unreadable_absent_ids() -> None:
    """Absent ids owned elsewhere (or possibly owned) fail closed."""
    plan = _queued_plan("unused::foreign")
    state: dict = {"issues": {}}

    assert queue_boundary_ready(state, plan) is True
    assert (
        queue_boundary_ready(state, plan, other_state_ids={"unused::foreign"})
        is False
    )
    assert queue_boundary_ready(state, plan, has_unreadable_sibling=True) is False


def test_boundary_not_ready_for_protected_queued_review() -> None:
    """Held review work stays mid-cycle: queued protected ids are served."""
    plan = _queued_plan("review::held")
    plan["epic_triage_meta"] = {"protected_review_issue_ids": ["review::held"]}
    state = {"issues": {"review::held": _issue("review::held", detector="review")}}

    assert queue_boundary_ready(state, plan) is False


def test_boundary_ready_for_suppressed_canonical_request_only() -> None:
    """A suppressing profile hides persisted requests from every lane."""
    request = _unassessed_request()
    plan = _queued_plan(request["id"])
    state = {
        "issues": {request["id"]: request},
        "work_items": {request["id"]: dict(request)},
        "scan_metadata": {"python": {"profile": "objective"}},
    }

    assert queue_boundary_ready(state, plan) is True


def test_reconcile_boundary_pipeline_fires_for_suppressed_queue() -> None:
    """The boundary block runs when the only queued id is unserved."""
    issue = _issue("unused::a")
    issue["suppressed"] = True
    plan = _queued_plan("unused::a")
    state = {"issues": {"unused::a": issue}}

    result = reconcile_plan(plan, state, target_strict=95.0)

    assert result.communicate_score is not None or result.create_plan is not None
    assert result.lifecycle_phase == LIFECYCLE_PHASE_SCAN


def test_auto_cluster_issues_is_noop_mid_cycle() -> None:
    state = {
        "issues": {
            "unused::a": _issue("unused::a"),
            "unused::b": _issue("unused::b"),
        }
    }
    plan = empty_plan()
    plan["queue_order"] = ["unused::a"]
    plan["plan_start_scores"] = {"strict": 80.0}

    changes = auto_cluster_issues(plan, state)

    assert changes == 0
    assert plan["clusters"] == {}


def test_queue_snapshot_executes_review_items_promoted_into_active_cluster() -> None:
    """Active cluster with items in queue_order → EXECUTE phase."""
    state = {
        "issues": {
            "review::a": _issue("review::a", detector="review"),
        }
    }
    plan = empty_plan()
    plan["queue_order"] = ["review::a"]
    plan["plan_start_scores"] = {"strict": 80.0}
    plan["refresh_state"] = {
        "lifecycle_phase": "execute",
        "postflight_scan_completed_at_scan_count": 1,
    }
    plan["epic_triage_meta"] = {
        "triaged_ids": ["review::a"],
        "issue_snapshot_hash": "stable",
    }
    plan["clusters"] = {
        "epic/review": {
            "name": "epic/review",
            "issue_ids": ["review::a"],
            "execution_status": "active",
        }
    }

    snapshot = build_queue_snapshot(state, plan=plan)

    assert snapshot.phase == LIFECYCLE_PHASE_EXECUTE
    assert [item["id"] for item in snapshot.execution_items] == ["review::a"]


def test_reconcile_preserves_completed_live_active_review_board() -> None:
    state = _review_issue_state("review::a")
    plan = empty_plan()
    plan["queue_order"] = ["review::a"]
    plan["refresh_state"] = {"postflight_scan_completed_at_scan_count": 1}
    plan["epic_triage_meta"] = {
        "last_completed_at": "2026-01-01T00:00:00+00:00",
        "triaged_ids": ["review::a"],
        "triage_stages": {},
        "issue_snapshot_hash": review_issue_snapshot_hash(state),
    }
    plan["clusters"] = {
        "manual/review": {
            "name": "manual/review",
            "issue_ids": ["review::a"],
            "execution_status": "active",
        }
    }

    first = reconcile_plan(plan, state, target_strict=95.0)
    second = reconcile_plan(plan, state, target_strict=95.0)

    assert first.lifecycle_phase == LIFECYCLE_PHASE_EXECUTE
    assert second.lifecycle_phase == LIFECYCLE_PHASE_EXECUTE
    assert plan["refresh_state"]["lifecycle_phase"] == "execute"
    snapshot = build_queue_snapshot(state, plan=plan)
    assert snapshot.phase == LIFECYCLE_PHASE_EXECUTE
    assert [item["id"] for item in snapshot.execution_items] == ["review::a"]


def test_force_rescan_releases_completed_live_active_review_board() -> None:
    state = _review_issue_state("review::a")
    plan = empty_plan()
    plan["queue_order"] = ["review::a"]
    plan["refresh_state"] = {"lifecycle_phase": "execute"}
    plan["epic_triage_meta"] = {
        "last_completed_at": "2026-01-01T00:00:00+00:00",
        "triaged_ids": ["review::a"],
        "triage_stages": {},
        "issue_snapshot_hash": review_issue_snapshot_hash(state),
    }
    plan["clusters"] = {
        "manual/review": {
            "name": "manual/review",
            "issue_ids": ["review::a"],
            "execution_status": "active",
        }
    }

    result = reconcile_plan(plan, state, target_strict=95.0, force_rescan=True)

    assert result.lifecycle_phase == LIFECYCLE_PHASE_REVIEW_POSTFLIGHT
    assert plan["refresh_state"]["lifecycle_phase"] == "plan"


def test_queue_snapshot_executes_review_items_explicitly_in_queue_order() -> None:
    """Review items explicitly persisted in queue_order are executable.

    Review import can add findings directly to queue_order before any manual
    cluster triage has run. The execution queue must honor that durable plan
    ordering; otherwise `amussis next` reports "nothing to do" while status
    and plan both show open planned review work.
    """
    state = {
        "issues": {
            "review::a": _issue("review::a", detector="review"),
        }
    }
    plan = empty_plan()
    plan["queue_order"] = ["review::a"]
    plan["refresh_state"] = {
        "lifecycle_phase": "plan",
        "postflight_scan_completed_at_scan_count": 1,
    }

    snapshot = build_queue_snapshot(state, plan=plan)

    assert snapshot.phase == LIFECYCLE_PHASE_EXECUTE
    assert [item["id"] for item in snapshot.execution_items] == ["review::a"]


def test_queue_snapshot_keeps_unpromoted_review_cluster_in_postflight() -> None:
    """Review cluster (execution_status: review) → postflight, not execute."""
    state = {
        "issues": {
            "review::a": _issue("review::a", detector="review"),
        }
    }
    plan = empty_plan()
    plan["epic_triage_meta"] = {
        "triaged_ids": ["review::a"],
        "issue_snapshot_hash": "stable",
    }
    plan["refresh_state"] = {"postflight_scan_completed_at_scan_count": 1}
    plan["clusters"] = {
        "manual/review": {
            "name": "manual/review",
            "issue_ids": ["review::a"],
            "execution_status": "review",
        }
    }

    snapshot = build_queue_snapshot(state, plan=plan)

    assert live_planned_queue_empty(plan) is True
    assert snapshot.phase == LIFECYCLE_PHASE_REVIEW_POSTFLIGHT
    assert [item["id"] for item in snapshot.execution_items] == ["review::a"]


def test_phase_isolation_mixed_objective_and_unpromoted_review() -> None:
    """Objective work in queue + unpromoted review findings → only objective
    items in execution, review stays postflight."""
    state = {
        "issues": {
            "unused::obj": _issue("unused::obj"),
            "review::rev": _issue("review::rev", detector="review"),
        }
    }
    plan = empty_plan()
    plan["queue_order"] = ["unused::obj"]
    plan["plan_start_scores"] = {"strict": 80.0}
    plan["refresh_state"] = {
        "lifecycle_phase": "execute",
        "postflight_scan_completed_at_scan_count": 1,
    }
    plan["epic_triage_meta"] = {
        "triaged_ids": ["review::rev"],
        "issue_snapshot_hash": "stable",
    }
    plan["clusters"] = {
        "manual/review": {
            "name": "manual/review",
            "issue_ids": ["review::rev"],
            "execution_status": "review",
        }
    }

    snapshot = build_queue_snapshot(state, plan=plan)

    assert snapshot.phase == LIFECYCLE_PHASE_EXECUTE
    execution_ids = [item["id"] for item in snapshot.execution_items]
    assert "unused::obj" in execution_ids
    assert "review::rev" not in execution_ids


def test_queue_snapshot_execute_mode_keeps_execution_phase_with_scan_item() -> None:
    """Persisted execute mode keeps queued work live even when re-scan is pending."""
    state = {
        "issues": {
            "unused::obj": _issue("unused::obj"),
        }
    }
    plan = empty_plan()
    plan["queue_order"] = ["unused::obj"]
    plan["plan_start_scores"] = {"strict": 80.0}
    plan["refresh_state"] = {"lifecycle_phase": "execute"}

    snapshot = build_queue_snapshot(state, plan=plan)

    assert snapshot.phase == LIFECYCLE_PHASE_EXECUTE
    assert [item["id"] for item in snapshot.execution_items] == ["unused::obj"]
    assert WORKFLOW_RUN_SCAN_ID in [item["id"] for item in snapshot.all_scan_items]


def test_postflight_phase_stays_exclusive_when_new_execute_items_exist() -> None:
    """A queued objective and the postflight assessment are one live queue.

    Reconcile queues stale dimensions (non-deferrable), so this plan holds the
    assessment ID as well. Under the queue rule, execution serves exactly the
    live queue: both the already-queued objective and the assessment item are
    served while the phase names the postflight gate.
    """
    state = {
        "issues": {
            "unused::obj": _issue("unused::obj"),
        },
        "dimension_scores": {
            "Naming quality": {
                "score": 70.0,
                "strict": 70.0,
                "failing": 1,
                "detectors": {
                    "subjective_assessment": {"dimension_key": "naming_quality"},
                },
            },
        },
        "subjective_assessments": {
            "naming_quality": {"score": 70.0, "needs_review_refresh": True},
        },
    }
    plan = empty_plan()
    plan["queue_order"] = [
        "unused::obj",
        "subjective::naming_quality",
        "workflow::communicate-score",
        "triage::observe",
    ]
    plan["refresh_state"] = {
        "postflight_scan_completed_at_scan_count": 5,
        "lifecycle_phase": "plan",
    }
    plan["plan_start_scores"] = {"strict": 70.0, "overall": 70.0}

    snapshot = build_queue_snapshot(state, plan=plan)

    assert snapshot.phase == LIFECYCLE_PHASE_ASSESSMENT_POSTFLIGHT
    assert [item["id"] for item in snapshot.execution_items] == [
        "unused::obj",
        "subjective_review::.::naming_quality",
    ]


def test_postflight_execute_items_reappear_after_postflight_drains() -> None:
    """Once postflight items are done, queued execute work becomes live again."""
    state = {
        "issues": {
            "unused::obj": _issue("unused::obj"),
        },
    }
    plan = empty_plan()
    plan["queue_order"] = ["unused::obj"]
    plan["refresh_state"] = {
        "postflight_scan_completed_at_scan_count": 5,
        "lifecycle_phase": "plan",
    }

    snapshot = build_queue_snapshot(state, plan=plan)

    assert snapshot.phase == LIFECYCLE_PHASE_EXECUTE
    assert [item["id"] for item in snapshot.execution_items] == ["unused::obj"]


def test_sticky_postflight_advances_through_remaining_subphases() -> None:
    """Sticky postflight respects the fixed ordered sequence while active."""
    state = {"issues": {}}

    workflow_plan = empty_plan()
    workflow_plan["queue_order"] = ["workflow::communicate-score", "triage::observe"]
    workflow_plan["refresh_state"] = {
        "postflight_scan_completed_at_scan_count": 5,
        "lifecycle_phase": "plan",
    }
    workflow_snapshot = build_queue_snapshot(state, plan=workflow_plan)
    assert workflow_snapshot.phase == LIFECYCLE_PHASE_WORKFLOW_POSTFLIGHT

    triage_plan = empty_plan()
    triage_plan["queue_order"] = ["triage::observe"]
    triage_plan["refresh_state"] = {
        "postflight_scan_completed_at_scan_count": 5,
        "lifecycle_phase": "plan",
    }
    triage_snapshot = build_queue_snapshot(state, plan=triage_plan)
    assert triage_snapshot.phase == LIFECYCLE_PHASE_TRIAGE_POSTFLIGHT


def test_phantom_resurrection_guard_overrides_not_in_queue() -> None:
    """Items in overrides/clusters but NOT in queue_order must NOT be treated
    as live queue work."""
    plan = empty_plan()
    plan["queue_order"] = []
    plan["overrides"] = {
        "unused::ghost": {
            "issue_id": "unused::ghost",
            "cluster": "manual/ghost",
        }
    }
    plan["clusters"] = {
        "manual/ghost": {
            "name": "manual/ghost",
            "issue_ids": ["unused::ghost"],
            "execution_status": "active",
        }
    }

    assert live_planned_queue_empty(plan) is True

    state = {"issues": {"unused::ghost": _issue("unused::ghost")}}
    snapshot = build_queue_snapshot(state, plan=plan)

    assert snapshot.phase != LIFECYCLE_PHASE_EXECUTE or not any(
        item["id"] == "unused::ghost"
        for item in snapshot.execution_items
        if not item.get("kind") == "cluster"
    )


def test_stuck_queue_guard_removed_item_stays_gone() -> None:
    """Item removed from queue_order but still in overrides/clusters is NOT
    resurrected into the live queue."""
    plan = empty_plan()
    plan["queue_order"] = ["unused::kept"]
    plan["overrides"] = {
        "unused::removed": {
            "issue_id": "unused::removed",
            "cluster": "manual/old",
        }
    }
    plan["clusters"] = {
        "manual/old": {
            "name": "manual/old",
            "issue_ids": ["unused::removed"],
            "execution_status": "active",
        }
    }

    assert live_planned_queue_empty(plan) is False

    state = {
        "issues": {
            "unused::kept": _issue("unused::kept"),
            "unused::removed": _issue("unused::removed"),
        }
    }
    snapshot = build_queue_snapshot(state, plan=plan)

    execution_ids = {item["id"] for item in snapshot.execution_items}
    assert "unused::kept" in execution_ids
    assert "unused::removed" not in execution_ids


def test_queue_snapshot_judgment_objective_reachable_behind_promoted_trivia() -> None:
    """Queued satd trivia must not hide the unqueued eval() judgment smell.

    Regression for the queue inversion: the persisted queue holds a
    synthetic planning step plus promoted satd trivia, neither of which
    is execution ownership over the judgment finding. The eval smell
    (detector ``smells``, ``needs_judgment``) is never auto-queued, so
    queue-gating made it invisible while trivia was served. The
    unqueued ``unused`` finding stays gated (queue ownership holds for
    non-judgment work) and the synthetic item is not execution work.
    """
    plan = empty_plan()
    plan["queue_order"] = ["workflow::create-plan", "satd::src/trivia.py"]
    plan["plan_start_scores"] = {"strict": 80.0}
    plan["refresh_state"] = {"lifecycle_phase": "execute"}
    state = {
        "issues": {
            "satd::src/trivia.py": _issue("satd::src/trivia.py", detector="satd"),
            "smells::src/app.py::eval_exec": _issue(
                "smells::src/app.py::eval_exec", detector="smells"
            ),
            "unused::src/b.py::symbol": _issue("unused::src/b.py::symbol"),
        }
    }

    snapshot = build_queue_snapshot(state, plan=plan)

    assert snapshot.phase == LIFECYCLE_PHASE_EXECUTE
    execution_ids = {item["id"] for item in snapshot.execution_items}
    assert "satd::src/trivia.py" in execution_ids
    assert "smells::src/app.py::eval_exec" in execution_ids
    assert "unused::src/b.py::symbol" not in execution_ids
    assert "workflow::create-plan" not in execution_ids


def test_clear_score_communicated_sentinel() -> None:
    """Helper removes the sentinel key; missing key is a no-op."""
    plan = empty_plan()
    plan["previous_plan_start_scores"] = {"strict": 80.0}

    clear_score_communicated_sentinel(plan)
    assert "previous_plan_start_scores" not in plan

    clear_score_communicated_sentinel(plan)
    assert "previous_plan_start_scores" not in plan


def test_sentinel_blocks_communicate_score_reinjection() -> None:
    """When the sentinel is set, communicate-score does not re-inject."""
    from amussis.engine._plan.sync.workflow import sync_communicate_score_needed

    plan = empty_plan()
    plan["previous_plan_start_scores"] = {"strict": 80.0}
    state: dict = {"issues": {}}

    result = sync_communicate_score_needed(plan, state)
    assert not result.changes

    clear_score_communicated_sentinel(plan)
    assert "previous_plan_start_scores" not in plan


def test_workflow_injected_ids_aggregates_both_gates() -> None:
    from amussis.engine._plan.schema.constants import QueueSyncResult
    from amussis.engine._plan.sync.pipeline import ReconcileResult

    result = ReconcileResult(
        communicate_score=QueueSyncResult(
            injected=[WORKFLOW_COMMUNICATE_SCORE_ID],
        ),
        create_plan=QueueSyncResult(
            injected=[WORKFLOW_CREATE_PLAN_ID],
        ),
    )

    ids = result.workflow_injected_ids
    assert WORKFLOW_COMMUNICATE_SCORE_ID in ids
    assert WORKFLOW_CREATE_PLAN_ID in ids
    assert len(ids) == 2


def test_workflow_injected_ids_empty_when_no_gates_fire() -> None:
    from amussis.engine._plan.sync.pipeline import ReconcileResult

    result = ReconcileResult()
    assert result.workflow_injected_ids == []


def test_lifecycle_does_not_persist_when_unchanged() -> None:
    """If the resolved phase matches the current lifecycle_phase value,
    lifecycle_phase_changed should be False."""
    state = {"issues": {}}
    plan = empty_plan()

    result1 = reconcile_plan(plan, state, target_strict=95.0)
    assert result1.lifecycle_phase_changed is True

    result2 = reconcile_plan(plan, state, target_strict=95.0)
    assert result2.lifecycle_phase == result1.lifecycle_phase
    assert result2.lifecycle_phase_changed is False


def test_pipeline_does_not_seed_plan_start_scores() -> None:
    """reconcile_plan never writes plan_start_scores — that's scan-specific."""
    state = {"issues": {}}
    plan = empty_plan()
    assert not plan.get("plan_start_scores")

    reconcile_plan(plan, state, target_strict=95.0)

    assert not plan.get("plan_start_scores")


def test_current_scores_abstains_on_an_unmeasured_state() -> None:
    """The pipeline's baseline input must never be a seeded placeholder.

    ``empty_state()`` seeds the four score fields with ``0``; ``score_snapshot``
    coerced them to ``0.0`` and ``_rebaseline_plan_start_scores``'s
    ``strict is None`` guard then never fired, so a real ``plan_start_scores``
    was persisted as zeros on ``plan_reconstruction`` states.
    """
    from amussis.engine._state.schema import empty_state

    snapshot = _current_scores(empty_state())
    assert (snapshot.strict, snapshot.overall, snapshot.objective, snapshot.verified) == (
        None,
        None,
        None,
        None,
    )

    scanned = dict(empty_state())
    scanned["last_scan"] = "2026-03-08T00:00:00Z"
    scanned["strict_score"] = 74.0
    measured = _current_scores(scanned)
    assert measured.strict == 74.0


def test_pipeline_does_not_mark_postflight_scan_complete() -> None:
    """reconcile_plan never sets postflight_scan_completed_at_scan_count."""
    state = {"issues": {}}
    plan = empty_plan()

    reconcile_plan(plan, state, target_strict=95.0)

    refresh = plan.get("refresh_state", {})
    assert "postflight_scan_completed_at_scan_count" not in refresh


def test_fresh_boundary_empty_state_resolves_scan_phase() -> None:
    """Empty state + no plan_start_scores → fresh boundary → scan phase."""
    state = {"issues": {}}
    plan = empty_plan()

    snapshot = build_queue_snapshot(state, plan=plan)

    assert snapshot.phase == LIFECYCLE_PHASE_SCAN


def test_promoted_execution_survives_unscored_review_resurfacing() -> None:
    """A boundary refresh must not let initial review starve promoted work."""
    objective_id = "unused::obj"
    subjective_id = "subjective::naming_quality"
    assessment_id = "subjective_review::.::naming_quality"
    objective = _issue(objective_id)
    assessment = _issue(assessment_id, detector="subjective_review")
    assessment["detail"] = {"dimension": "naming_quality"}
    state = {
        "issues": {objective_id: objective, assessment_id: assessment},
        "work_items": {
            objective_id: dict(objective),
            assessment_id: dict(assessment),
        },
        "scan_count": 2,
        "dimension_scores": {
            "Naming quality": {
                "score": 0.0,
                "strict": 0.0,
                "failing": 0,
                "checks": 1,
                "detectors": {
                    "subjective_assessment": {
                        "dimension_key": "naming_quality",
                        "placeholder": True,
                    }
                },
            }
        },
        "subjective_assessments": {
            "naming_quality": {"score": 0.0, "placeholder": True}
        },
    }
    plan = empty_plan()
    plan["queue_order"] = [objective_id]
    plan["promoted_ids"] = [objective_id]
    plan["skipped"] = {
        subjective_id: {
            "issue_id": subjective_id,
            "kind": "temporary",
            "review_after": None,
            "skipped_at_scan": 1,
        }
    }

    result = reconcile_plan(plan, state, target_strict=95.0)
    snapshot = build_queue_snapshot(state, plan=plan)

    assert result.subjective is not None
    assert result.subjective.resurfaced == []
    assert subjective_id not in plan.get("skipped", {})
    assert result.lifecycle_phase == LIFECYCLE_PHASE_EXECUTE
    assert snapshot.phase == LIFECYCLE_PHASE_EXECUTE
    assert [item["id"] for item in snapshot.execution_items] == [objective_id]
    backlog_ids = {item["id"] for item in snapshot.backlog_items}
    assert subjective_id not in backlog_ids
    assert assessment_id in backlog_ids


_T4_ID = "smells::src/app.py::eval_exec"


def _objective_mechanical_state() -> dict:
    issue = {
        "id": _T4_ID,
        "detector": "smells",
        "status": "open",
        "file": "src/app.py",
        "tier": 4,
        "confidence": "high",
        "summary": "eval() call",
        "detail": {},
    }
    return {
        "work_items": {issue["id"]: issue},
        "issues": {issue["id"]: issue},
        "scan_count": 1,
        "dimension_scores": {
            "Naming quality": {
                "score": 0.0,
                "strict": 0.0,
                "failing": 0,
                "checks": 1,
                "detectors": {
                    "subjective_assessment": {
                        "dimension_key": "naming_quality",
                        "placeholder": True,
                    }
                },
            }
        },
        "subjective_assessments": {
            "naming_quality": {"score": 0.0, "placeholder": True}
        },
        "scan_metadata": {
            "source": "scan",
            "python": {
                "scan_profile": "objective",
                "last_scan": "2026-01-01T00:00:00+00:00",
                "scan_count": 1,
            },
        },
    }


def test_objective_queue_empty_t4_serves_first_without_subjective_synthesis() -> None:
    state = _objective_mechanical_state()
    plan = empty_plan()
    snapshot = build_queue_snapshot(state, plan=plan)
    assert snapshot.phase == LIFECYCLE_PHASE_EXECUTE
    assert snapshot.execution_items[0]["id"] == _T4_ID
    presented = [
        *snapshot.execution_items,
        *snapshot.all_initial_review_items,
        *snapshot.all_postflight_assessment_items,
    ]
    assert all(item["detector"] != "subjective_review" for item in presented)
    assert snapshot.subjective_initial_count == 0


def test_objective_queue_empty_pipeline_snapshot_and_persisted_agree() -> None:
    """Fresh unqueued mechanical work is real work for the pipeline too."""
    state = _objective_mechanical_state()
    plan = empty_plan()
    assert plan["queue_order"] == []
    snapshot = build_queue_snapshot(state, plan=plan)
    assert snapshot.phase == LIFECYCLE_PHASE_EXECUTE
    assert snapshot.execution_items[0]["id"] == _T4_ID
    result = reconcile_plan(plan, state, target_strict=95.0)
    assert result.lifecycle_phase == LIFECYCLE_PHASE_EXECUTE
    assert plan["refresh_state"]["lifecycle_phase"] == "execute"
    snapshot = build_queue_snapshot(state, plan=plan)
    assert snapshot.phase == LIFECYCLE_PHASE_EXECUTE
    assert _T4_ID in {item["id"] for item in snapshot.execution_items}


def test_objective_workflow_only_queue_pipeline_and_snapshot_agree() -> None:
    state = _objective_mechanical_state()
    plan = empty_plan()
    plan["queue_order"] = [WORKFLOW_CREATE_PLAN_ID]
    result = reconcile_plan(plan, state, target_strict=95.0)
    snapshot = build_queue_snapshot(state, plan=plan)
    assert result.lifecycle_phase == LIFECYCLE_PHASE_EXECUTE
    assert plan["refresh_state"]["lifecycle_phase"] == "execute"
    assert snapshot.phase == LIFECYCLE_PHASE_EXECUTE
    assert _T4_ID in {item["id"] for item in snapshot.execution_items}


def test_objective_config_zone_only_work_is_not_execution() -> None:
    """A sole config-zone smells finding is zone-excluded from the snapshot.

    The pipeline must not call it real work either: ``build_issue_items``
    skips detectors their stored zone excludes, so neither surface may
    present execute for work nothing serves.
    """
    state = _objective_mechanical_state()
    state["work_items"][_T4_ID]["zone"] = "config"
    plan = empty_plan()
    assert has_executable_objective_work(state, plan) is False
    snapshot = build_queue_snapshot(state, plan=plan)
    assert _T4_ID not in {item["id"] for item in snapshot.execution_items}
    assert snapshot.phase != LIFECYCLE_PHASE_EXECUTE
    result = reconcile_plan(plan, state, target_strict=95.0)
    assert result.lifecycle_phase != LIFECYCLE_PHASE_EXECUTE
    assert plan["refresh_state"]["lifecycle_phase"] != "execute"
    assert build_queue_snapshot(state, plan=plan).phase == result.lifecycle_phase


def test_objective_low_confidence_threshold_and_forced_queue_exception() -> None:
    """Below-threshold confidence hides unqueued work; live queue forces it.

    ``smells`` declares a medium standalone threshold, so a low-confidence
    finding is builder-ineligible until it is live-queued, where the
    forced-ids exception keeps it served.
    """
    state = _objective_mechanical_state()
    state["work_items"][_T4_ID]["confidence"] = "low"
    plan = empty_plan()
    assert has_executable_objective_work(state, plan) is False
    unqueued = build_queue_snapshot(state, plan=plan)
    assert _T4_ID not in {item["id"] for item in unqueued.execution_items}
    plan["queue_order"] = [_T4_ID]
    assert has_executable_objective_work(state, plan) is True
    snapshot = build_queue_snapshot(state, plan=plan)
    assert [item["id"] for item in snapshot.execution_items] == [_T4_ID]


def test_objective_review_board_gate_excludes_untriaged_objective() -> None:
    """An active review board owns execution; untriaged objectives wait.

    With triage current and an executable review finding, the snapshot
    filters explicit objectives to board/triaged IDs — the sole T4 here is
    untriaged, so neither surface may call this execute. Triaging the T4
    makes it executable again.
    """
    review_id = "review::src/app.py::own"
    state = _objective_mechanical_state()
    review = {
        "id": review_id,
        "detector": "review",
        "status": "open",
        "file": "src/app.py",
        "tier": 3,
        "confidence": "high",
        "summary": "ownership defect",
        "detail": {"dimension": "design_coherence"},
    }
    state["work_items"][review_id] = review
    state["issues"][review_id] = review
    plan = empty_plan()
    plan["epic_triage_meta"] = {
        "last_completed_at": "2026-01-01T00:00:00Z",
        "triaged_ids": [review_id],
    }
    assert has_executable_objective_work(state, plan) is False
    snapshot = build_queue_snapshot(state, plan=plan)
    assert _T4_ID not in {item["id"] for item in snapshot.execution_items}
    assert snapshot.phase != LIFECYCLE_PHASE_EXECUTE

    plan["epic_triage_meta"]["triaged_ids"] = [review_id, _T4_ID]
    assert has_executable_objective_work(state, plan) is True
    plan["epic_triage_meta"]["triaged_ids"] = [review_id]

    result = reconcile_plan(plan, state, target_strict=95.0)
    assert result.lifecycle_phase != LIFECYCLE_PHASE_EXECUTE
    assert plan["refresh_state"]["lifecycle_phase"] != "execute"
    assert build_queue_snapshot(state, plan=plan).phase == result.lifecycle_phase


def test_objective_pipeline_snapshot_and_persisted_phase_agree_on_execute() -> None:
    state = _objective_mechanical_state()
    plan = empty_plan()
    plan["queue_order"] = [_T4_ID, WORKFLOW_CREATE_PLAN_ID]
    plan["refresh_state"] = {"lifecycle_phase": "plan"}
    result = reconcile_plan(plan, state, target_strict=95.0)
    snapshot = build_queue_snapshot(state, plan=plan)
    assert result.lifecycle_phase == LIFECYCLE_PHASE_EXECUTE
    assert plan["refresh_state"]["lifecycle_phase"] == "execute"
    assert snapshot.phase == LIFECYCLE_PHASE_EXECUTE
    assert _T4_ID in {item["id"] for item in snapshot.execution_items}
    assert _T4_ID in plan["queue_order"]


def test_objective_profile_keeps_imported_review_judgement_executable() -> None:
    review_id = "review::src/app.py::ownership"
    state = _objective_mechanical_state()
    review = {
        "id": review_id,
        "detector": "review",
        "status": "open",
        "file": "src/app.py",
        "tier": 3,
        "confidence": "high",
        "summary": "Ownership defect",
        "detail": {"dimension": "design_coherence"},
    }
    state["work_items"][review_id] = review
    state["issues"] = state["work_items"]
    plan = empty_plan()
    plan["queue_order"] = [review_id]
    snapshot = build_queue_snapshot(state, plan=plan)
    assert review_id in {item["id"] for item in snapshot.execution_items}
    assert snapshot.all_initial_review_items == ()
