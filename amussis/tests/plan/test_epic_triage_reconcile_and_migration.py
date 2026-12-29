"""Epic triage reconciliation, compatibility, and migration tests."""

from __future__ import annotations

from amussis.engine._plan.sync.reconcile import reconcile_plan_after_scan
from amussis.engine._plan.schema import (
    empty_plan,
    ensure_plan_defaults,
    triage_clusters,
)
from amussis.tests.plan._epic_triage_fixtures import (
    empty_state,
    epic_cluster,
    review_state,
)


class TestReconcileWithEpics:
    def test_removes_dead_issues_from_epics(self):
        plan = empty_plan()
        plan["clusters"]["epic/test"] = epic_cluster(
            "epic/test",
            issue_ids=["r1", "r2"],
            dismissed=[],
            status="pending",
        )
        state = review_state("r1")
        result = reconcile_plan_after_scan(plan, state)
        assert plan["clusters"]["epic/test"]["issue_ids"] == ["r1"]
        assert result.changes > 0

    def test_deletes_empty_epics(self):
        plan = empty_plan()
        plan["clusters"]["epic/dead"] = epic_cluster(
            "epic/dead",
            issue_ids=["r1"],
            dismissed=[],
            status="pending",
        )
        state = empty_state()
        reconcile_plan_after_scan(plan, state)
        assert "epic/dead" not in plan["clusters"]

    def test_marks_completed_epics(self):
        plan = empty_plan()
        plan["clusters"]["epic/done"] = epic_cluster(
            "epic/done",
            issue_ids=["r1"],
            dismissed=["r2"],
            status="pending",
        )
        state = {"issues": {
            "r2": {"status": "open", "detector": "review"},
        }}
        reconcile_plan_after_scan(plan, state)
        assert "epic/done" not in plan["clusters"]


class TestOperationsCompat:
    def test_create_cluster_rejects_epic_prefix(self):
        from amussis.engine._plan.operations.cluster_ops import create_cluster
        plan = empty_plan()
        try:
            create_cluster(plan, "epic/test")
            raise AssertionError("Should have raised ValueError")
        except ValueError as e:
            assert "epic/" in str(e)

    def test_set_focus_with_epic(self):
        from amussis.engine._plan.operations.lifecycle import set_focus
        plan = empty_plan()
        plan["clusters"]["epic/test"] = epic_cluster(
            "epic/test",
            issue_ids=["r1"],
            created_at="2025-01-01",
            updated_at="2025-01-01",
        )
        set_focus(plan, "epic/test")
        assert plan["active_cluster"] == "epic/test"
        assert "epic/test" in plan["clusters"]


class TestEpicMigration:
    def test_migrates_epics_to_clusters(self):
        plan = {
            "version": 3,
            "created": "2025-01-01",
            "updated": "2025-01-01",
            "epics": {
                "epic/cleanup": {
                    "name": "epic/cleanup",
                    "thesis": "Clean up dead code",
                    "direction": "delete",
                    "issue_ids": ["r1", "r2"],
                    "status": "pending",
                    "agent_safe": True,
                    "dependency_order": 1,
                    "action_steps": ["step 1"],
                    "dismissed": ["r3"],
                    "supersedes": [],
                    "source_clusters": [],
                    "triage_version": 1,
                    "created_at": "2025-01-01",
                    "updated_at": "2025-01-01",
                }
            },
        }
        ensure_plan_defaults(plan)
        assert "epics" not in plan
        assert "epic/cleanup" in plan["clusters"]
        cluster = plan["clusters"]["epic/cleanup"]
        assert cluster["thesis"] == "Clean up dead code"
        assert cluster["direction"] == "delete"
        assert cluster["issue_ids"] == ["r1", "r2"]
        assert cluster["auto"] is True
        assert cluster["cluster_key"] == "epic::epic/cleanup"
        assert cluster["agent_safe"] is True
        assert cluster["status"] == "pending"

    def test_migration_does_not_overwrite_existing_cluster(self):
        plan = {
            "version": 3,
            "created": "2025-01-01",
            "updated": "2025-01-01",
            "clusters": {
                "epic/existing": {
                    "name": "epic/existing",
                    "description": "Already here",
                    "issue_ids": ["r1"],
                    "auto": True,
                    "cluster_key": "epic::epic/existing",
                    "thesis": "Already migrated",
                }
            },
            "epics": {
                "epic/existing": {
                    "name": "epic/existing",
                    "thesis": "Old thesis",
                    "direction": "merge",
                    "issue_ids": ["r1", "r2"],
                    "status": "pending",
                }
            },
        }
        ensure_plan_defaults(plan)
        assert "epics" not in plan
        assert plan["clusters"]["epic/existing"]["thesis"] == "Already migrated"

    def test_triage_clusters_helper(self):
        plan = empty_plan()
        plan["clusters"]["epic/a"] = {
            "name": "epic/a", "thesis": "do thing", "issue_ids": [],
            "auto": True, "cluster_key": "epic::epic/a",
        }
        plan["clusters"]["auto/b"] = {
            "name": "auto/b", "issue_ids": [], "auto": True, "cluster_key": "auto::b",
        }
        result = triage_clusters(plan)
        assert "epic/a" in result
        assert "auto/b" not in result
