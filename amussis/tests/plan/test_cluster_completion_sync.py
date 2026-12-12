"""Write-door cluster status sync regression pins (D-enrich).

The scan-boundary reconcile used to be the only place an active manual
cluster transitioned to ``done``: a cluster whose last member was
permanently skipped (or false-positive marked) stayed ``active`` until
the next scan, so a stale-active zero-open cluster swept into the triage
enrichment scope. The shared syncNow runs at every disposition write
door (skip / unskip / reopen / backlog, and the resolve living-plan)
with the scan reconcile's exact resolution semantics.
"""

from __future__ import annotations

import copy

import pytest

from amussis import state as state_mod
from amussis.engine._plan.operations.cluster import (
    add_to_cluster,
    create_cluster,
    sync_manual_cluster_statuses,
)
from amussis.engine._plan.schema import ensure_plan_defaults
from amussis.engine._plan.scan_issue_reconcile import reconcile_plan_after_scan
from amussis.engine._state.schema import empty_state
from amussis.engine.plan_state import empty_plan

_ATTEST = "I have actually reviewed this and I am not gaming the score."


def _plan_with_cluster(*members: str) -> dict:
    plan = empty_plan()
    plan["queue_order"] = list(members)
    ensure_plan_defaults(plan)
    create_cluster(plan, "my-cluster")
    add_to_cluster(plan, "my-cluster", list(members))
    plan["clusters"]["my-cluster"]["execution_status"] = "active"
    return plan


def _state_with_statuses(statuses: dict[str, str]) -> dict:
    state = empty_state()
    for fid, status in statuses.items():
        issue = state_mod.make_issue(
            "test", "test.py", fid, tier=1, confidence="high", summary=fid,
        )
        issue["status"] = status
        state["work_items"][fid] = issue
    return state


def _cluster_done_entries(plan: dict) -> list[dict]:
    return [
        entry for entry in plan["execution_log"]
        if entry.get("action") == "cluster_done"
    ]


# --- shared helper semantics -------------------------------------------


def test_sync_completes_active_cluster_when_all_members_resolved() -> None:
    plan = _plan_with_cluster("a", "b")
    state = _state_with_statuses({"a": "fixed", "b": "wontfix"})

    completed, reactivated = sync_manual_cluster_statuses(plan, state)

    assert completed == ["my-cluster"]
    assert reactivated == []
    assert plan["clusters"]["my-cluster"]["execution_status"] == "done"
    entries = _cluster_done_entries(plan)
    assert len(entries) == 1
    assert entries[0]["cluster_name"] == "my-cluster"
    assert entries[0]["actor"] == "system"
    assert entries[0]["detail"]["reason"] == "all items resolved in state"


def test_sync_counts_false_positive_as_resolved() -> None:
    """Canonical resolved set includes false_positive (enums.resolved_statuses)."""
    plan = _plan_with_cluster("a")
    state = _state_with_statuses({"a": "false_positive"})

    completed, _ = sync_manual_cluster_statuses(plan, state)

    assert completed == ["my-cluster"]
    assert plan["clusters"]["my-cluster"]["execution_status"] == "done"


def test_sync_missing_member_blocks_completion() -> None:
    """A member absent from state is not resolved evidence: leave active."""
    plan = _plan_with_cluster("a", "b")
    state = _state_with_statuses({"a": "fixed"})

    completed, _ = sync_manual_cluster_statuses(plan, state)

    assert completed == []
    assert plan["clusters"]["my-cluster"]["execution_status"] == "active"


def test_sync_leaves_cluster_active_with_open_member() -> None:
    plan = _plan_with_cluster("a", "b")
    state = _state_with_statuses({"a": "fixed", "b": "open"})

    completed, _ = sync_manual_cluster_statuses(plan, state)

    assert completed == []
    assert plan["clusters"]["my-cluster"]["execution_status"] == "active"
    assert _cluster_done_entries(plan) == []


def test_sync_leaves_cluster_active_with_temporary_skip() -> None:
    """Temporary skips park members (deferred); they never complete a cluster."""
    plan = _plan_with_cluster("a")
    plan["skipped"]["a"] = {"kind": "temporary"}
    state = _state_with_statuses({"a": "deferred"})

    completed, _ = sync_manual_cluster_statuses(plan, state)

    assert completed == []
    assert plan["clusters"]["my-cluster"]["execution_status"] == "active"


def test_sync_completes_cluster_with_durable_skip_member() -> None:
    """Durable skips are inert: a permanently skipped sole member completes."""
    plan = _plan_with_cluster("a")
    plan["skipped"]["a"] = {"kind": "permanent"}
    state = _state_with_statuses({"a": "wontfix"})

    completed, _ = sync_manual_cluster_statuses(plan, state)

    assert completed == ["my-cluster"]
    assert plan["clusters"]["my-cluster"]["execution_status"] == "done"


def test_sync_reactivates_done_cluster_for_open_member() -> None:
    plan = _plan_with_cluster("a", "b")
    plan["clusters"]["my-cluster"]["execution_status"] = "done"
    state = _state_with_statuses({"a": "open", "b": "fixed"})

    completed, reactivated = sync_manual_cluster_statuses(plan, state)

    assert completed == []
    assert reactivated == ["my-cluster"]
    assert plan["clusters"]["my-cluster"]["execution_status"] == "active"
    entries = [
        e for e in plan["execution_log"] if e.get("action") == "cluster_reactivated"
    ]
    assert len(entries) == 1
    assert entries[0]["issue_ids"] == ["a"]


def test_sync_does_not_reactivate_for_durable_skip_open_member() -> None:
    """Durable skips stay inert even when state inconsistently reports open."""
    plan = _plan_with_cluster("a")
    plan["clusters"]["my-cluster"]["execution_status"] = "done"
    plan["skipped"]["a"] = {"kind": "permanent"}
    state = _state_with_statuses({"a": "open"})

    completed, reactivated = sync_manual_cluster_statuses(plan, state)

    assert reactivated == []
    assert plan["clusters"]["my-cluster"]["execution_status"] == "done"


def test_sync_skips_auto_clusters_and_epics_by_default() -> None:
    """Auto status is owned by auto-cluster sync; epic status is owned by
    epic reconciliation. The resolve living-plan opts into epic
    completion explicitly (its long-pinned behavior)."""
    plan = _plan_with_cluster("a")
    plan["clusters"]["auto/one"] = {
        "auto": True,
        "issue_ids": ["a"],
        "execution_status": "active",
    }
    plan["clusters"]["epic/one"] = {
        "issue_ids": ["a"],
        "execution_status": "active",
    }
    state = _state_with_statuses({"a": "fixed"})

    completed, _ = sync_manual_cluster_statuses(plan, state)

    assert completed == ["my-cluster"]
    assert plan["clusters"]["auto/one"]["execution_status"] == "active"
    assert plan["clusters"]["epic/one"]["execution_status"] == "active"

    completed, _ = sync_manual_cluster_statuses(plan, state, include_epic=True)
    assert completed == ["epic/one"]
    assert plan["clusters"]["epic/one"]["execution_status"] == "done"


def test_sync_never_reactivates_epic_clusters() -> None:
    """Epic reactivation is owned by epic reconciliation (scan semantics)."""
    plan = _plan_with_cluster("a")
    plan["clusters"]["epic/one"] = {
        "issue_ids": ["a"],
        "execution_status": "done",
    }
    state = _state_with_statuses({"a": "open"})

    _, reactivated = sync_manual_cluster_statuses(plan, state)

    assert reactivated == []
    assert plan["clusters"]["epic/one"]["execution_status"] == "done"


def test_sync_is_idempotent() -> None:
    plan = _plan_with_cluster("a")
    state = _state_with_statuses({"a": "fixed"})

    first, _ = sync_manual_cluster_statuses(plan, state)
    second, _ = sync_manual_cluster_statuses(plan, state)

    assert first == ["my-cluster"]
    assert second == []
    assert len(_cluster_done_entries(plan)) == 1


def test_scan_reconcile_still_completes_stale_active_cluster() -> None:
    """The scan boundary keeps the same transition via the shared helper."""
    plan = _plan_with_cluster("a", "b")
    state = _state_with_statuses({"a": "fixed", "b": "false_positive"})

    result = reconcile_plan_after_scan(plan, state)

    assert "my-cluster" in result.clusters_completed
    assert plan["clusters"]["my-cluster"]["execution_status"] == "done"


# --- write-door integration (plan_state_transaction) --------------------
# These drive the real command handlers against persisted files: the
# cluster must transition at the disposition write, with no scan between.


def _seed_files(tmp_path, members: dict[str, str]):
    """Persist a state+plan pair with one active manual cluster."""
    state_file = tmp_path / "state.json"
    plan_file = tmp_path / "plan.json"
    state = empty_state()
    state["last_scan"] = "2026-03-01T00:00:00+00:00"
    state["scan_count"] = 3
    ids: dict[str, str] = {}
    for name, status in members.items():
        issue = state_mod.make_issue(
            "smells", "src/module.py", name, tier=2, confidence="high", summary=name,
        )
        issue["status"] = status
        state["work_items"][issue["id"]] = issue
        ids[name] = issue["id"]
    plan = empty_plan()
    plan["queue_order"] = list(ids.values())
    ensure_plan_defaults(plan)
    create_cluster(plan, "my-cluster")
    add_to_cluster(plan, "my-cluster", list(ids.values()))
    plan["clusters"]["my-cluster"]["execution_status"] = "active"
    state_mod.save_state(state, state_file)
    from amussis.engine.plan_state import save_plan

    save_plan(plan, plan_file)
    return state_file, plan_file, ids


def _skip_args(runtime_state, state_file, issue_id: str, *, permanent: bool):
    import argparse

    from amussis.app.commands.helpers.command_runtime import CommandRuntime

    return argparse.Namespace(
        runtime=CommandRuntime(
            config={}, state=copy.deepcopy(runtime_state), state_path=state_file,
        ),
        patterns=[issue_id],
        reason="waiting on the release" if not permanent else None,
        review_after=None,
        permanent=permanent,
        false_positive=False,
        note="intentional debt" if permanent else None,
        attest=(
            _ATTEST
            if permanent
            else "I have actually reflected and I am not deferring this for lazy reasons."
        ),
        confirm=True,
    )


def test_permanent_skip_of_last_member_completes_cluster_at_write(
    tmp_path, monkeypatch,
) -> None:
    """Pin (a): permanent skip of the last open member completes now, no scan."""
    from amussis.app.commands.plan.override import skip as override_skip
    from amussis.engine.plan_state import load_plan

    state_file, plan_file, ids = _seed_files(tmp_path, {"a": "open", "b": "fixed"})
    runtime_state = state_mod.load_state(state_file)

    override_skip.cmd_plan_skip(
        _skip_args(runtime_state, state_file, ids["a"], permanent=True)
    )

    plan = load_plan(plan_file)
    assert plan["clusters"]["my-cluster"]["execution_status"] == "done"
    assert plan["skipped"][ids["a"]]["kind"] == "permanent"
    state = state_mod.load_state(state_file)
    assert state["work_items"][ids["a"]]["status"] == "wontfix"


def test_temporary_skip_does_not_complete_cluster_at_write(
    tmp_path, monkeypatch,
) -> None:
    """A temporary skip parks the member; the cluster stays active."""
    from amussis.app.commands.plan.override import skip as override_skip
    from amussis.engine.plan_state import load_plan

    state_file, plan_file, ids = _seed_files(tmp_path, {"a": "open", "b": "fixed"})
    runtime_state = state_mod.load_state(state_file)

    override_skip.cmd_plan_skip(
        _skip_args(runtime_state, state_file, ids["a"], permanent=False)
    )

    plan = load_plan(plan_file)
    assert plan["clusters"]["my-cluster"]["execution_status"] == "active"
    assert plan["skipped"][ids["a"]]["kind"] == "temporary"


def test_reopen_reactivates_done_cluster_at_write(tmp_path) -> None:
    """Reopening a member of a done cluster reactivates it at the write."""
    from amussis.app.commands.plan.override.plan_verbs import cmd_plan_reopen
    from amussis.engine.plan_state import load_plan

    state_file, plan_file, ids = _seed_files(tmp_path, {"a": "fixed"})
    plan_doc = load_plan(plan_file)
    plan_doc["clusters"]["my-cluster"]["execution_status"] = "done"
    from amussis.engine.plan_state import save_plan

    save_plan(plan_doc, plan_file)

    import argparse

    cmd_plan_reopen(argparse.Namespace(patterns=[ids["a"]], state=str(state_file)))

    plan = load_plan(plan_file)
    assert plan["clusters"]["my-cluster"]["execution_status"] == "active"
    state = state_mod.load_state(state_file)
    assert state["work_items"][ids["a"]]["status"] == "open"


def test_sync_malformed_only_membership_never_completes() -> None:
    """A cluster whose raw membership holds no string ids never completes.

    ensure_plan_defaults normalizes membership on sync entry: non-string
    ids are dropped (and log/override recovery may re-add ids), so the
    sync sees the normalized shape. This pins that an unstructured
    cluster with no recoverable members stays active — no vacuous
    all() completion on an empty evidence set.
    """
    plan = empty_plan()
    ensure_plan_defaults(plan)
    plan["clusters"]["blob"] = {
        "name": "blob",
        "issue_ids": [42, None],
        "execution_status": "active",
    }
    state = _state_with_statuses({"a": "fixed"})

    completed, reactivated = sync_manual_cluster_statuses(plan, state)

    assert completed == []
    assert reactivated == []
    assert plan["clusters"]["blob"]["execution_status"] == "active"


def test_sync_only_names_scopes_the_sweep() -> None:
    """Unrelated stale clusters are not transitioned by a scoped sync."""
    plan = _plan_with_cluster("a")
    plan["clusters"]["stale"] = {
        "issue_ids": ["a"],
        "execution_status": "active",
    }
    state = _state_with_statuses({"a": "fixed"})

    completed, _ = sync_manual_cluster_statuses(plan, state, only_names={"my-cluster"})

    assert completed == ["my-cluster"]
    assert plan["clusters"]["stale"]["execution_status"] == "active"


def test_scan_reconcile_never_completes_epic_or_auto_clusters() -> None:
    """Scan-time exclusion is deliberate: epic status is owned by epic
    reconciliation and auto status by auto-cluster sync; the old scan
    completion sweep touched neither in practice (epics were pruned or
    left to the resolve living-plan). Pinned explicitly."""
    plan = _plan_with_cluster("a")
    plan["clusters"]["epic/one"] = {
        "issue_ids": ["a"],
        "execution_status": "active",
    }
    plan["clusters"]["auto/one"] = {
        "auto": True,
        "issue_ids": ["a"],
        "execution_status": "active",
    }
    state = _state_with_statuses({"a": "fixed"})

    result = reconcile_plan_after_scan(plan, state)

    assert "my-cluster" in result.clusters_completed
    assert "epic/one" not in result.clusters_completed
    # auto/one completes via the pre-existing supersede→empty path (member
    # 'a' is superseded and stripped, then the emptied cluster completes) —
    # pre-existing scan behavior, unchanged by the shared sync.
    assert plan["clusters"]["auto/one"]["execution_status"] == "done"


def test_unskip_reactivates_cluster_completed_by_skip(tmp_path) -> None:
    """Unskipping the member that completed a cluster reactivates it."""
    from amussis.app.commands.plan.override import skip as override_skip
    from amussis.engine.plan_state import load_plan

    state_file, plan_file, ids = _seed_files(tmp_path, {"a": "open", "b": "fixed"})
    runtime_state = state_mod.load_state(state_file)
    override_skip.cmd_plan_skip(
        _skip_args(runtime_state, state_file, ids["a"], permanent=True)
    )
    plan_doc = load_plan(plan_file)
    assert plan_doc["clusters"]["my-cluster"]["execution_status"] == "done"

    import argparse

    from amussis.app.commands.helpers.command_runtime import CommandRuntime

    fresh_state = state_mod.load_state(state_file)
    override_skip.cmd_plan_unskip(
        argparse.Namespace(
            runtime=CommandRuntime(
                config={}, state=fresh_state, state_path=state_file,
            ),
            patterns=[ids["a"]],
            force=True,
        )
    )

    plan = load_plan(plan_file)
    assert ids["a"] not in plan["skipped"]
    assert plan["clusters"]["my-cluster"]["execution_status"] == "active"
    state = state_mod.load_state(state_file)
    assert state["work_items"][ids["a"]]["status"] == "open"


def test_backlog_reactivates_done_cluster_at_write(tmp_path) -> None:
    """Backlog reopens a deferred member in state; its done cluster
    reactivates at the same write (membership is retained by backlog)."""
    import argparse

    from amussis.app.commands.helpers.command_runtime import CommandRuntime
    from amussis.app.commands.plan.override import skip as override_skip
    from amussis.engine.plan_state import load_plan, save_plan

    state_file, plan_file, ids = _seed_files(tmp_path, {"a": "deferred", "b": "fixed"})
    plan_doc = load_plan(plan_file)
    plan_doc["clusters"]["my-cluster"]["execution_status"] = "done"
    plan_doc["queue_order"] = [fid for fid in plan_doc["queue_order"] if fid != ids["a"]]
    plan_doc["skipped"][ids["a"]] = {"issue_id": ids["a"], "kind": "temporary"}
    save_plan(plan_doc, plan_file)

    fresh_state = state_mod.load_state(state_file)
    override_skip.cmd_plan_backlog(
        argparse.Namespace(
            runtime=CommandRuntime(
                config={}, state=fresh_state, state_path=state_file,
            ),
            patterns=[ids["a"]],
        )
    )

    plan = load_plan(plan_file)
    assert ids["a"] not in plan["skipped"]
    assert plan["clusters"]["my-cluster"]["execution_status"] == "active"
    assert ids["a"] in plan["clusters"]["my-cluster"]["issue_ids"]
    state = state_mod.load_state(state_file)
    assert state["work_items"][ids["a"]]["status"] == "open"
    reactivated = [
        e for e in plan["execution_log"] if e.get("action") == "cluster_reactivated"
    ]
    assert len(reactivated) == 1
    assert reactivated[0]["actor"] == "user"
