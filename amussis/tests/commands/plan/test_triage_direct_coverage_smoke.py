"""Direct-coverage smoke tests for triage helper modules."""

from __future__ import annotations

import argparse

from amussis.engine.plan_state import cluster_issue_ids, empty_plan, save_plan
from amussis.engine._plan.triage.plan_state_access import ensure_execution_log
import amussis.app.commands.plan.triage.command as triage_command_mod
from amussis.app.commands.plan.triage.completion_flow import count_log_activity_since
from amussis.engine._plan.triage.review_coverage import triage_coverage
from amussis.engine._plan.triage.stage_queue import has_triage_in_queue
import amussis.app.commands.plan.triage.services as triage_services_mod
import amussis.app.commands.plan.triage.display.layout as layout_mod


def test_triage_helper_modules_direct_coverage_smoke() -> None:
    assert has_triage_in_queue({}) is False
    assert triage_coverage({}) == (0, 0, {})
    assert cluster_issue_ids({"issue_ids": [" a ", "a", "b"]}) == ["a", "b"]

    services = triage_services_mod.default_triage_services()
    assert isinstance(services, triage_services_mod.TriageServices)
    assert services.load_plan is not None and services.save_plan is not None



def test_triage_display_layout_resolves_clusters_and_short_ids() -> None:
    """The layout helpers the dashboard renders with must actually resolve."""
    clusters = {"c1": {"issue_ids": ["a", "b"]}, "c2": {"issue_ids": ["c"]}}
    assert layout_mod.find_cluster_for("b", clusters) == "c1"
    assert layout_mod.find_cluster_for("c", clusters) == "c2"
    assert layout_mod.find_cluster_for("missing", clusters) is None

    assert layout_mod.short_issue_id("python::dead_code::abcdef12345") == "abcdef12"
    assert layout_mod.short_issue_id("plain-id") == "plain-id"

    assert layout_mod.is_synthetic_id("triage::abc") is True
    assert layout_mod.is_synthetic_id("plain-id") is False


def test_triage_command_delegates_to_the_workflow_and_services(monkeypatch) -> None:
    """`cmd_plan_triage` must hand the workflow the factory's services object.

    Asserted on the call, not on imports: both names are imported into this
    module, so an import-only check stays green if the call is replaced by a
    hand-rolled body that never consults the services layer.
    """
    sentinel_services = object()
    received: dict[str, object] = {}

    monkeypatch.setattr(
        triage_command_mod, "default_triage_services", lambda: sentinel_services
    )

    def _fake_workflow(args, *, services, require_issue_inventory_fn):
        received["args"] = args
        received["services"] = services
        received["inventory_fn"] = require_issue_inventory_fn

    monkeypatch.setattr(triage_command_mod, "run_triage_workflow", _fake_workflow)

    args = argparse.Namespace(command="plan", stage="observe")
    triage_command_mod.cmd_plan_triage(args)

    assert received["args"] is args
    assert received["services"] is sentinel_services
    assert received["inventory_fn"] is not None


def test_count_log_activity_since_ignores_malformed_entries() -> None:
    plan = {
        "execution_log": [
            {"timestamp": "2026-01-01T00:00:00Z", "action": "resolve"},
            {"timestamp": "2026-01-01T00:00:00Z", "action": 123},
            {"timestamp": 123, "action": "skip"},
            {"action": "skip"},
            {"timestamp": "2026-01-01T00:00:00Z"},
            "bad-entry",
        ]
    }
    counts = count_log_activity_since(plan, "2025-12-31T00:00:00Z")
    assert counts == {"resolve": 1}


def test_count_log_activity_since_includes_all_entries_when_since_is_none() -> None:
    plan = {
        "execution_log": [
            {"timestamp": "2026-01-01T00:00:00Z", "action": "resolve"},
            {"timestamp": "2026-01-02T00:00:00Z", "action": "skip"},
            {"timestamp": "2026-01-03T00:00:00Z", "action": "done"},
        ]
    }

    counts = count_log_activity_since(plan, None)

    assert counts == {"resolve": 1, "skip": 1, "done": 1}


def test_ensure_execution_log_replaces_malformed_entries_in_plan() -> None:
    plan = {
        "execution_log": [
            {"timestamp": "2026-01-01T00:00:00Z", "action": "resolve"},
            "bad-entry",
            123,
        ]
    }

    normalized = ensure_execution_log(plan)

    assert normalized == [{"timestamp": "2026-01-01T00:00:00Z", "action": "resolve"}]
    assert plan["execution_log"] == normalized


def test_default_triage_services_rotates_backup_once(tmp_path) -> None:
    """A triage command saves several times; only the first may rotate.

    Every stage command takes one services bundle and saves the stage record
    and then its log entry. The bundle owns the transaction, so ``.bak`` stays
    the document the command started from instead of the intermediate record.
    """
    services = triage_services_mod.default_triage_services()
    plan = empty_plan()
    plan["queue_order"] = ["review::a.py::issue-1"]
    save_plan(plan)
    plan_file = tmp_path / ".amussis" / "plan.json"
    before = plan_file.read_bytes()
    plan["queue_order"].append("review::a.py::issue-2")
    services.save_plan(plan)
    plan["queue_order"].append("review::a.py::issue-3")
    services.save_plan(plan)

    assert plan_file.with_suffix(".json.bak").read_bytes() == before
