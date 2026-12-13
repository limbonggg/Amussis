"""Tests for plan reconciliation — supersede, prune, cluster desync fix."""

from __future__ import annotations

from amussis.engine._plan.operations.cluster_ops import add_to_cluster, create_cluster
from amussis.engine._plan.sync.reconcile import reconcile_plan_after_scan
from amussis.engine._plan.schema import (
    empty_plan,
    ensure_plan_defaults,
)


def _plan_with_queue(*ids: str) -> dict:
    plan = empty_plan()
    plan["queue_order"] = list(ids)
    return plan


def _state_with_issues(*ids: str, status: str = "open") -> dict:
    issues = {}
    for fid in ids:
        issues[fid] = {
            "id": fid,
            "status": status,
            "detector": "test",
            "file": "test.py",
            "tier": 1,
            "confidence": "high",
            "summary": f"Issue {fid}",
        }
    return {"issues": issues, "scan_count": 5}


def test_supersede_clears_override_cluster_ref():
    """When a issue is superseded, its override cluster ref should be cleared."""
    plan = _plan_with_queue("a", "b")
    ensure_plan_defaults(plan)

    create_cluster(plan, "my-cluster")
    add_to_cluster(plan, "my-cluster", ["a"])

    assert plan["overrides"]["a"]["cluster"] == "my-cluster"

    state = _state_with_issues("b")

    result = reconcile_plan_after_scan(plan, state)
    assert "a" in result.superseded

    override = plan["overrides"].get("a")
    assert override is not None
    assert override.get("cluster") is None


def test_supersede_preserves_note_in_override():
    """Superseding should preserve the note in the override (for history)."""
    plan = _plan_with_queue("a")
    ensure_plan_defaults(plan)

    plan["overrides"]["a"] = {
        "issue_id": "a",
        "note": "important context",
        "cluster": None,
        "created_at": "2025-01-01T00:00:00+00:00",
    }

    state = _state_with_issues()
    reconcile_plan_after_scan(plan, state)

    assert plan["superseded"]["a"]["note"] == "important context"


def test_supersede_removes_from_cluster_issue_ids():
    """Superseded issue should be removed from cluster issue_ids."""
    plan = _plan_with_queue("a", "b")
    ensure_plan_defaults(plan)

    create_cluster(plan, "my-cluster")
    add_to_cluster(plan, "my-cluster", ["a", "b"])

    state = _state_with_issues("b")
    reconcile_plan_after_scan(plan, state)

    assert "a" not in plan["clusters"]["my-cluster"]["issue_ids"]
    assert "b" in plan["clusters"]["my-cluster"]["issue_ids"]


def test_reconcile_clears_focus_when_focused_cluster_becomes_empty():
    """Reconcile should exit focus mode when the focused cluster loses its last issue."""
    plan = _plan_with_queue("a")
    ensure_plan_defaults(plan)
    create_cluster(plan, "my-cluster")
    add_to_cluster(plan, "my-cluster", ["a"])
    plan["active_cluster"] = "my-cluster"

    state = _state_with_issues()
    result = reconcile_plan_after_scan(plan, state)

    assert "a" in result.superseded
    assert plan["clusters"]["my-cluster"]["issue_ids"] == []
    assert plan["active_cluster"] is None


def test_reconcile_logs_execution_entry():
    """Reconciliation should append a log entry when changes are made."""
    plan = _plan_with_queue("gone")
    ensure_plan_defaults(plan)
    state = _state_with_issues("alive")

    result = reconcile_plan_after_scan(plan, state)
    assert result.changes > 0

    log = plan.get("execution_log", [])
    assert len(log) >= 1
    entry = log[-1]
    assert entry["action"] == "reconcile"
    assert entry["actor"] == "system"
    assert "superseded_count" in entry["detail"]


def test_reconcile_no_log_when_no_changes():
    """No log entry when reconciliation makes no changes."""
    plan = _plan_with_queue("a")
    ensure_plan_defaults(plan)
    state = _state_with_issues("a")

    result = reconcile_plan_after_scan(plan, state)
    assert result.changes == 0

    log = plan.get("execution_log", [])
    reconcile_entries = [e for e in log if e["action"] == "reconcile"]
    assert len(reconcile_entries) == 0


def test_reconcile_clears_protected_skip_before_status_sync():
    """A scan boundary must not turn a protected hold into triaged_out."""
    plan = empty_plan()
    plan["skipped"]["held"] = {
        "issue_id": "held",
        "kind": "triaged_out",
    }
    plan["epic_triage_meta"] = {
        "protected_review_issue_ids": ["held"],
    }
    state = _state_with_issues("held")

    reconcile_plan_after_scan(plan, state)

    assert state["issues"]["held"]["status"] == "open"
    assert "held" not in plan["skipped"]


def test_reconcile_prunes_existing_superseded_references():
    """Already-superseded IDs should not linger in queue_order or clusters."""
    plan = _plan_with_queue("a", "b")
    ensure_plan_defaults(plan)
    plan["superseded"]["a"] = {
        "original_id": "a",
        "status": "superseded",
        "superseded_at": "2026-01-01T00:00:00+00:00",
    }
    plan["promoted_ids"] = ["a"]
    create_cluster(plan, "my-cluster")
    add_to_cluster(plan, "my-cluster", ["a", "b"])

    result = reconcile_plan_after_scan(plan, _state_with_issues("b"))

    assert result.changes > 0
    assert "a" not in plan["queue_order"]
    assert "a" not in plan["promoted_ids"]
    assert "a" not in plan["clusters"]["my-cluster"]["issue_ids"]


def test_reconcile_supersedes_resolved_action_references():
    """Resolved IDs should not linger as queue/promoted/cluster work."""
    plan = _plan_with_queue("a", "b")
    ensure_plan_defaults(plan)
    plan["promoted_ids"] = ["a", "b"]
    create_cluster(plan, "my-cluster")
    add_to_cluster(plan, "my-cluster", ["a", "b"])

    state = _state_with_issues("b")
    state["issues"]["a"] = {
        "id": "a",
        "status": "fixed",
        "detector": "test",
        "file": "test.py",
        "tier": 1,
        "confidence": "high",
        "summary": "Issue a",
    }

    result = reconcile_plan_after_scan(plan, state)

    assert "a" in result.superseded
    assert "a" not in plan["queue_order"]
    assert "a" not in plan["promoted_ids"]
    assert "a" not in plan["clusters"]["my-cluster"]["issue_ids"]
    assert "b" in plan["queue_order"]
    assert "b" in plan["promoted_ids"]


def test_reconcile_supersedes_system_false_positive_without_skip():
    """Detector corrections leave a supersession record, never a user skip."""
    plan = _plan_with_queue("schema-drift")
    ensure_plan_defaults(plan)
    plan["uncommitted_issues"] = ["schema-drift"]
    state = _state_with_issues("schema-drift", status="false_positive")
    state["issues"]["schema-drift"]["resolution_attestation"] = {
        "kind": "detector_semantic_correction",
    }

    result = reconcile_plan_after_scan(plan, state)

    assert "schema-drift" in result.superseded
    assert "schema-drift" not in plan["queue_order"]
    assert "schema-drift" in plan["superseded"]
    assert "schema-drift" not in plan["skipped"]
    assert "schema-drift" not in plan["uncommitted_issues"]


def test_reconcile_marks_active_cluster_done_when_all_items_resolved():
    """An active cluster whose items are all fixed/wontfix should become done."""
    plan = _plan_with_queue("a", "b")
    ensure_plan_defaults(plan)
    create_cluster(plan, "my-cluster")
    add_to_cluster(plan, "my-cluster", ["a", "b"])
    plan["clusters"]["my-cluster"]["execution_status"] = "active"

    state = _state_with_issues("a", "b", status="fixed")

    result = reconcile_plan_after_scan(plan, state)

    assert "my-cluster" in result.clusters_completed
    assert plan["clusters"]["my-cluster"]["execution_status"] == "done"


def test_reconcile_leaves_active_cluster_when_items_still_open():
    """An active cluster with open items should stay active."""
    plan = _plan_with_queue("a", "b")
    ensure_plan_defaults(plan)
    create_cluster(plan, "my-cluster")
    add_to_cluster(plan, "my-cluster", ["a", "b"])
    plan["clusters"]["my-cluster"]["execution_status"] = "active"

    state = _state_with_issues("b")
    state["issues"]["a"] = {
        "id": "a", "status": "fixed", "detector": "test",
        "file": "test.py", "tier": 1, "confidence": "high", "summary": "Issue a",
    }

    result = reconcile_plan_after_scan(plan, state)

    assert "my-cluster" not in result.clusters_completed
    assert plan["clusters"]["my-cluster"]["execution_status"] == "active"


def _reconcile_cluster_done_with_resolved_members(plan: dict, statuses: tuple[str, str]) -> None:
    """Drive the real chain: resolved members are superseded, cluster goes done."""
    state = _state_with_issues("a", "b")
    for fid, status in zip(("a", "b"), statuses):
        state["issues"][fid]["status"] = status
        if status == "auto_resolved":
            # The merge stamps a verified kind on every auto-resolution it
            # makes; scan-boundary cluster completion requires that
            # evidence (a bare kind=None auto_resolved does not complete).
            state["issues"][fid]["resolution_kind"] = "scan_absent"
    reconcile_plan_after_scan(plan, state)


def test_reconcile_reactivates_done_cluster_when_item_reappears():
    """Auto-resolved-then-reopened round trip: member restored, cluster active again."""
    plan = _plan_with_queue("a", "b")
    ensure_plan_defaults(plan)
    create_cluster(plan, "my-cluster")
    add_to_cluster(plan, "my-cluster", ["a", "b"])
    plan["clusters"]["my-cluster"]["execution_status"] = "active"

    _reconcile_cluster_done_with_resolved_members(plan, ("auto_resolved", "auto_resolved"))
    assert plan["clusters"]["my-cluster"]["execution_status"] == "done"
    assert plan["superseded"]["a"]["origin_cluster"] == "my-cluster"

    reopened = _state_with_issues("a")
    result = reconcile_plan_after_scan(plan, reopened)

    assert result.restored_ids == ["a"]
    assert result.clusters_reactivated == ["my-cluster"]
    assert "a" not in plan["superseded"]
    assert plan["clusters"]["my-cluster"]["issue_ids"] == ["a"]
    assert plan["clusters"]["my-cluster"]["execution_status"] == "active"
    assert "a" in plan["queue_order"]
    reactivated = [
        e for e in plan["execution_log"] if e["action"] == "cluster_reactivated"
    ]
    assert len(reactivated) == 1
    assert reactivated[0]["cluster_name"] == "my-cluster"
    assert reactivated[0]["issue_ids"] == ["a"]
    assert reactivated[0]["actor"] == "system"
    assert reactivated[0]["detail"]["reason"] == "cluster members actionable again"


def test_reconcile_reactivates_cluster_when_fixed_item_reappears():
    """A fixed-then-reopened item reactivates its cluster; dead siblings stay superseded."""
    plan = _plan_with_queue("a", "b")
    ensure_plan_defaults(plan)
    create_cluster(plan, "my-cluster")
    add_to_cluster(plan, "my-cluster", ["a", "b"])
    plan["clusters"]["my-cluster"]["execution_status"] = "active"

    _reconcile_cluster_done_with_resolved_members(plan, ("fixed", "fixed"))
    reopened = _state_with_issues("a")
    result = reconcile_plan_after_scan(plan, reopened)

    assert result.clusters_reactivated == ["my-cluster"]
    assert plan["clusters"]["my-cluster"]["execution_status"] == "active"
    assert plan["clusters"]["my-cluster"]["issue_ids"] == ["a"]
    assert "b" in plan["superseded"]


def test_reconcile_does_not_reactivate_cluster_whose_members_stay_resolved():
    """A done cluster with only resolved members across rescans is never reactivated."""
    plan = _plan_with_queue("a", "b")
    ensure_plan_defaults(plan)
    create_cluster(plan, "my-cluster")
    add_to_cluster(plan, "my-cluster", ["a", "b"])
    plan["clusters"]["my-cluster"]["execution_status"] = "active"

    _reconcile_cluster_done_with_resolved_members(plan, ("fixed", "fixed"))
    result = reconcile_plan_after_scan(plan, _state_with_issues("a", "b", status="wontfix"))

    assert result.clusters_reactivated == []
    assert plan["clusters"]["my-cluster"]["execution_status"] == "done"
    assert not [e for e in plan["execution_log"] if e["action"] == "cluster_reactivated"]


def test_reconcile_does_not_reactivate_cluster_for_permanently_skipped_member():
    """plan skip --permanent members never pull their done cluster back to active."""
    plan = _plan_with_queue("a")
    ensure_plan_defaults(plan)
    create_cluster(plan, "my-cluster")
    add_to_cluster(plan, "my-cluster", ["a"])
    plan["clusters"]["my-cluster"]["execution_status"] = "done"
    plan["skipped"]["a"] = {"kind": "permanent"}

    state = _state_with_issues("a")
    result = reconcile_plan_after_scan(plan, state)

    assert result.clusters_reactivated == []
    assert plan["clusters"]["my-cluster"]["execution_status"] == "done"
    assert state["issues"]["a"]["status"] == "wontfix"
    assert plan["skipped"]["a"]["kind"] == "permanent"
    assert not [e for e in plan["execution_log"] if e["action"] == "cluster_reactivated"]


def test_reconcile_keeps_done_cluster_done_for_deferred_member():
    """A temporary skip parks its member as deferred; completion stays authoritative."""
    plan = _plan_with_queue("a")
    ensure_plan_defaults(plan)
    create_cluster(plan, "my-cluster")
    add_to_cluster(plan, "my-cluster", ["a"])
    plan["clusters"]["my-cluster"]["execution_status"] = "done"
    plan["skipped"]["a"] = {"kind": "temporary"}

    state = _state_with_issues("a")
    result = reconcile_plan_after_scan(plan, state)

    assert state["issues"]["a"]["status"] == "deferred"
    assert result.clusters_reactivated == []
    assert plan["clusters"]["my-cluster"]["execution_status"] == "done"
    assert not [e for e in plan["execution_log"] if e["action"] == "cluster_reactivated"]


def test_reconcile_keeps_done_cluster_done_for_triaged_out_member():
    """A triaged-out member is parked, not actionable, and leaves its done cluster done."""
    plan = _plan_with_queue("a")
    ensure_plan_defaults(plan)
    create_cluster(plan, "my-cluster")
    add_to_cluster(plan, "my-cluster", ["a"])
    plan["clusters"]["my-cluster"]["execution_status"] = "done"
    plan["skipped"]["a"] = {"kind": "triaged_out"}

    state = _state_with_issues("a")
    result = reconcile_plan_after_scan(plan, state)

    assert state["issues"]["a"]["status"] == "triaged_out"
    assert result.clusters_reactivated == []
    assert plan["clusters"]["my-cluster"]["execution_status"] == "done"
    assert not [e for e in plan["execution_log"] if e["action"] == "cluster_reactivated"]


def test_reconcile_reactivates_mixed_done_cluster_for_open_member_only():
    """Only genuinely open members reactivate and are logged, never parked siblings."""
    plan = _plan_with_queue("a", "b")
    ensure_plan_defaults(plan)
    create_cluster(plan, "my-cluster")
    add_to_cluster(plan, "my-cluster", ["a", "b"])
    plan["clusters"]["my-cluster"]["execution_status"] = "done"
    plan["skipped"]["b"] = {"kind": "temporary"}

    state = _state_with_issues("a", "b")
    result = reconcile_plan_after_scan(plan, state)

    assert result.clusters_reactivated == ["my-cluster"]
    assert plan["clusters"]["my-cluster"]["execution_status"] == "active"
    assert state["issues"]["b"]["status"] == "deferred"
    reactivated = [
        e for e in plan["execution_log"] if e["action"] == "cluster_reactivated"
    ]
    assert len(reactivated) == 1
    assert reactivated[0]["issue_ids"] == ["a"]


def test_reconcile_unsupersedes_reappeared_issue_without_recorded_origin():
    """Legacy superseded entries (pre-origin) are un-superseded without reattachment."""
    plan = _plan_with_queue()
    ensure_plan_defaults(plan)
    plan["superseded"]["a"] = {
        "original_id": "a",
        "status": "superseded",
        "superseded_at": "2026-01-01T00:00:00+00:00",
    }

    result = reconcile_plan_after_scan(plan, _state_with_issues("a"))

    assert result.restored_ids == ["a"]
    assert "a" not in plan["superseded"]
    assert plan["clusters"] == {}


def test_reconcile_reactivates_done_cluster_holding_an_open_member():
    """A done cluster that still holds open work becomes active again."""
    plan = _plan_with_queue("a")
    ensure_plan_defaults(plan)
    create_cluster(plan, "my-cluster")
    add_to_cluster(plan, "my-cluster", ["a"])
    plan["clusters"]["my-cluster"]["execution_status"] = "done"

    result = reconcile_plan_after_scan(plan, _state_with_issues("a"))

    assert result.clusters_reactivated == ["my-cluster"]
    assert plan["clusters"]["my-cluster"]["execution_status"] == "active"


def _plan_with_auto_cluster(issue_id: str) -> dict:
    """Build a plan whose single cluster is auto-owned."""
    plan = _plan_with_queue(issue_id)
    ensure_plan_defaults(plan)
    create_cluster(plan, "my-cluster")
    add_to_cluster(plan, "my-cluster", [issue_id])
    cluster = plan["clusters"].pop("my-cluster")
    cluster["name"] = "auto/my-cluster"
    cluster["auto"] = True
    plan["clusters"]["auto/my-cluster"] = cluster
    plan["overrides"][issue_id]["cluster"] = "auto/my-cluster"
    return plan


def test_reconcile_leaves_auto_cluster_status_to_auto_cluster_sync():
    """Auto clusters own their execution status; reconcile never flips them."""
    plan = _plan_with_auto_cluster("a")
    plan["clusters"]["auto/my-cluster"]["execution_status"] = "done"

    result = reconcile_plan_after_scan(plan, _state_with_issues("a"))

    assert result.clusters_reactivated == []
    assert plan["clusters"]["auto/my-cluster"]["execution_status"] == "done"
    assert not [e for e in plan["execution_log"] if e["action"] == "cluster_reactivated"]


def test_reconcile_records_no_origin_cluster_for_auto_cluster_members():
    """Auto-cluster membership is re-derived by auto sync, not by reconcile."""
    plan = _plan_with_auto_cluster("a")

    result = reconcile_plan_after_scan(
        plan, _state_with_issues("a", status="auto_resolved")
    )

    assert "a" in result.superseded
    assert "origin_cluster" not in plan["superseded"]["a"]


def test_reconcile_keeps_permanently_skipped_reappearance_out_of_its_cluster():
    """A permanently skipped issue that reappears keeps its done cluster done."""
    plan = _plan_with_queue("a", "b")
    ensure_plan_defaults(plan)
    create_cluster(plan, "my-cluster")
    add_to_cluster(plan, "my-cluster", ["a", "b"])
    plan["clusters"]["my-cluster"]["execution_status"] = "active"

    _reconcile_cluster_done_with_resolved_members(plan, ("fixed", "fixed"))
    assert plan["clusters"]["my-cluster"]["execution_status"] == "done"

    plan["skipped"]["a"] = {"kind": "permanent"}
    result = reconcile_plan_after_scan(plan, _state_with_issues("a"))

    assert result.restored_ids == []
    assert result.clusters_reactivated == []
    assert plan["clusters"]["my-cluster"]["execution_status"] == "done"
    assert plan["clusters"]["my-cluster"]["issue_ids"] == []
    assert plan["skipped"]["a"]["kind"] == "permanent"
