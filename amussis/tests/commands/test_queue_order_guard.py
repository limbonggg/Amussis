"""Tests for queue order guard in resolve command."""

from __future__ import annotations

import argparse
import copy
import importlib
from unittest.mock import MagicMock

import pytest

from amussis.engine._plan.persistence import save_plan
from amussis.engine._plan.schema import (
    empty_plan,
    ensure_plan_defaults,
)


def _import_guard():
    """Import _check_queue_order_guard, patching away the render dependency."""
    import amussis.app.commands.resolve.cmd as cmd_mod
    return cmd_mod._check_queue_order_guard


def _get_guard_fn():
    """Return the guard function, handling circular import gracefully."""
    try:
        return _import_guard()
    except ImportError:
        import sys
        stub = MagicMock()
        modules_to_stub = [
            "amussis.app.commands.helpers.score_update",
            "amussis.app.commands.scan.helpers",
        ]
        saved = {}
        for mod_name in modules_to_stub:
            if mod_name in sys.modules:
                saved[mod_name] = sys.modules[mod_name]
            sys.modules[mod_name] = stub

        import amussis.app.commands.resolve.cmd as cmd_mod
        importlib.reload(cmd_mod)
        fn = cmd_mod._check_queue_order_guard

        for mod_name in modules_to_stub:
            if mod_name in saved:
                sys.modules[mod_name] = saved[mod_name]
            else:
                sys.modules.pop(mod_name, None)
        return fn


_check_queue_order_guard = _get_guard_fn()


def _state_with_issues(*ids: str) -> dict:
    work_items = {}
    for fid in ids:
        work_items[fid] = {
            "id": fid,
            "status": "open",
            "detector": "unused",
            "file": "test.py",
            "tier": 1,
            "confidence": "high",
            "summary": f"Issue {fid}",
        }
    return {"work_items": work_items, "issues": work_items, "scan_count": 5}


def _setup_plan(tmp_path, monkeypatch, queue_order: list[str], clusters: dict | None = None):
    """Create and save a plan with given queue order, monkeypatch PLAN_FILE."""
    import amussis.engine._plan.persistence as persist_mod

    plan_file = tmp_path / "plan.json"
    plan = empty_plan()
    ensure_plan_defaults(plan)
    plan["queue_order"] = queue_order
    if clusters:
        plan["clusters"] = clusters
    save_plan(plan, plan_file)
    monkeypatch.setattr(persist_mod.locking, "PLAN_FILE", plan_file)


def test_guard_blocks_out_of_order(tmp_path, monkeypatch, capsys):
    """Resolving item #2 when item #1 is next should be blocked."""
    state = _state_with_issues("a", "b", "c")
    _setup_plan(tmp_path, monkeypatch, ["a", "b", "c"])

    blocked = _check_queue_order_guard(state, ["b"], "fixed")
    assert blocked is True

    captured = capsys.readouterr()
    assert "b" in captured.out
    assert "plan order" in captured.out.lower() or "Queue order" in captured.out


def test_guard_allows_front_item(tmp_path, monkeypatch):
    """Resolving the front item should be allowed."""
    state = _state_with_issues("a", "b")
    _setup_plan(tmp_path, monkeypatch, ["a", "b"])

    blocked = _check_queue_order_guard(state, ["a"], "fixed")
    assert blocked is False


def test_guard_allows_non_fixed_status(tmp_path, monkeypatch):
    """Non-fixed statuses (wontfix, open) bypass the guard."""
    state = _state_with_issues("a", "b")
    _setup_plan(tmp_path, monkeypatch, ["a", "b"])

    blocked = _check_queue_order_guard(state, ["b"], "wontfix")
    assert blocked is False


def test_guard_allows_cluster_member(tmp_path, monkeypatch):
    """If the front item is a cluster, its members should be allowed."""
    state = _state_with_issues("a", "b", "c")
    _setup_plan(
        tmp_path, monkeypatch,
        ["a", "b", "c"],
        clusters={
            "auto/unused": {
                "name": "auto/unused",
                "auto": True,
                "cluster_key": "auto::unused",
                "issue_ids": ["a", "b"],
                "description": "Fix 2 unused",
                "action": "amussis autofix unused --dry-run",
                "user_modified": False,
            },
        },
    )

    blocked_a = _check_queue_order_guard(state, ["a"], "fixed")
    assert blocked_a is False

    blocked_b = _check_queue_order_guard(state, ["b"], "fixed")
    assert blocked_b is False


def test_guard_blocks_item_behind_cluster(tmp_path, monkeypatch, capsys):
    """Item behind a cluster should be blocked."""
    state = _state_with_issues("a", "b", "c")
    _setup_plan(
        tmp_path, monkeypatch,
        ["a", "b", "c"],
        clusters={
            "auto/unused": {
                "name": "auto/unused",
                "auto": True,
                "cluster_key": "auto::unused",
                "issue_ids": ["a", "b"],
                "description": "Fix 2 unused",
                "action": "amussis autofix unused --dry-run",
                "user_modified": False,
            },
        },
    )

    blocked = _check_queue_order_guard(state, ["c"], "fixed")
    assert blocked is True


def test_guard_no_plan(tmp_path, monkeypatch):
    """No living plan → no blocking."""
    import amussis.engine._plan.persistence as persist_mod

    plan_file = tmp_path / "nonexistent.json"
    monkeypatch.setattr(persist_mod.locking, "PLAN_FILE", plan_file)

    state = _state_with_issues("a")
    blocked = _check_queue_order_guard(state, ["a"], "fixed")
    assert blocked is False


def test_guard_empty_queue(tmp_path, monkeypatch):
    """Empty queue order → no blocking."""
    state = _state_with_issues("a")
    _setup_plan(tmp_path, monkeypatch, [])

    blocked = _check_queue_order_guard(state, ["a"], "fixed")
    assert blocked is False


def test_guard_prints_reorganize_commands(tmp_path, monkeypatch, capsys):
    """Blocked output should show plan reorder/skip/next commands."""
    state = _state_with_issues("a", "b")
    _setup_plan(tmp_path, monkeypatch, ["a", "b"])

    _check_queue_order_guard(state, ["b"], "fixed")
    captured = capsys.readouterr()
    assert "plan reorder" in captured.out
    assert "plan skip" in captured.out
    assert "next" in captured.out


def test_guard_skips_stale_ids_in_queue_order(tmp_path, monkeypatch):
    """Stale IDs at the front of queue_order should not block live items."""
    state = _state_with_issues("b", "c")
    _setup_plan(tmp_path, monkeypatch, ["stale", "b", "c"])

    blocked = _check_queue_order_guard(state, ["b"], "fixed")
    assert blocked is False


def test_guard_skips_resolved_ids_in_queue_order(tmp_path, monkeypatch):
    """Resolved (non-open) IDs at the front of queue_order should not block."""
    state = _state_with_issues("a", "b")
    state["work_items"]["a"]["status"] = "fixed"
    _setup_plan(tmp_path, monkeypatch, ["a", "b"])

    blocked = _check_queue_order_guard(state, ["b"], "fixed")
    assert blocked is False


def test_guard_cluster_with_stale_members(tmp_path, monkeypatch):
    """Cluster with stale members should not cause false queue-order violation."""
    state = _state_with_issues("a", "c")
    _setup_plan(
        tmp_path, monkeypatch,
        ["a", "stale_member", "c"],
        clusters={
            "auto/unused": {
                "name": "auto/unused",
                "auto": True,
                "cluster_key": "auto::unused",
                "issue_ids": ["a", "stale_member"],
                "description": "Fix 2 unused",
                "action": "amussis autofix unused --dry-run",
                "user_modified": False,
            },
        },
    )

    blocked = _check_queue_order_guard(state, ["auto/unused"], "fixed")
    assert blocked is False


def test_guard_ignores_cluster_with_only_auto_resolved_members(
    tmp_path, monkeypatch
):
    state = _state_with_issues("front", "a", "b")
    state["work_items"]["a"]["status"] = "auto_resolved"
    state["work_items"]["b"]["status"] = "auto_resolved"
    _setup_plan(
        tmp_path,
        monkeypatch,
        ["front", "a", "b"],
        clusters={
            "resolved-cluster": {
                "name": "resolved-cluster",
                "issue_ids": ["a", "b"],
            }
        },
    )

    assert (
        _check_queue_order_guard(
            state,
            ["resolved-cluster"],
            "fixed",
        )
        is False
    )


def test_guard_all_resolved_ids_stale(tmp_path, monkeypatch):
    """If all resolved IDs are stale, guard should not block."""
    state = _state_with_issues("a")
    _setup_plan(tmp_path, monkeypatch, ["stale_1", "stale_2", "a"])

    blocked = _check_queue_order_guard(state, ["stale_1"], "fixed")
    assert blocked is False


def test_guard_allows_objective_when_triage_pending_and_stale_cluster_exists(
    tmp_path, monkeypatch,
):
    """Triage-pending state must not surface stale cluster ahead of objective work."""
    state = {
        "issues": {
            "smells::src/a.py::x": {
                "id": "smells::src/a.py::x",
                "status": "open",
                "detector": "smells",
                "file": "src/a.py",
                "tier": 3,
                "confidence": "high",
                "summary": "x",
            },
        },
        "scan_count": 5,
        "dimension_scores": {
            "Naming quality": {
                "score": 70.0,
                "strict": 70.0,
                "failing": 1,
                "detectors": {
                    "subjective_assessment": {"dimension_key": "naming_quality"},
                },
            },
            "Error consistency": {
                "score": 72.0,
                "strict": 72.0,
                "failing": 1,
                "detectors": {
                    "subjective_assessment": {"dimension_key": "error_consistency"},
                },
            },
        },
        "subjective_assessments": {
            "naming_quality": {
                "score": 70.0,
                "needs_review_refresh": True,
                "stale_since": "2026-01-01T00:00:00+00:00",
            },
            "error_consistency": {
                "score": 72.0,
                "needs_review_refresh": True,
                "stale_since": "2026-01-01T00:00:00+00:00",
            },
        },
    }
    _setup_plan(
        tmp_path,
        monkeypatch,
        [
            "triage::observe",
            "subjective::naming_quality",
            "subjective::error_consistency",
            "smells::src/a.py::x",
        ],
        clusters={
            "auto/stale-review": {
                "name": "auto/stale-review",
                "auto": True,
                "cluster_key": "subjective::stale",
                "issue_ids": [
                    "subjective::naming_quality",
                    "subjective::error_consistency",
                ],
                "description": "Re-review stale dimensions",
                "action": "amussis review --prepare --dimensions naming_quality,error_consistency",
                "user_modified": False,
            },
        },
    )

    blocked = _check_queue_order_guard(state, ["smells::src/a.py::x"], "fixed")
    assert blocked is False


def test_guard_allows_front_planned_review_ids_even_if_synthetic_items_render_first(
    tmp_path, monkeypatch,
):
    state = {
        "issues": {
            "review::a": {
                "id": "review::a",
                "status": "open",
                "detector": "review",
                "file": "a.py",
                "tier": 1,
                "confidence": "high",
                "summary": "Review issue a",
            },
            "review::b": {
                "id": "review::b",
                "status": "open",
                "detector": "review",
                "file": "b.py",
                "tier": 1,
                "confidence": "high",
                "summary": "Review issue b",
            },
        },
        "scan_count": 5,
    }
    _setup_plan(tmp_path, monkeypatch, ["review::a", "review::b", "subjective::naming"])

    import amussis.app.commands.resolve.queue_guard as queue_guard_mod

    monkeypatch.setattr(
        queue_guard_mod,
        "build_work_queue",
        lambda *_args, **_kwargs: {
            "items": [
                {"id": "subjective::abstraction_fitness", "kind": "subjective_dimension"},
                {"id": "review::a", "kind": "issue"},
                {"id": "review::b", "kind": "issue"},
            ]
        },
    )

    blocked = _check_queue_order_guard(state, ["review::a", "review::b"], "fixed")
    assert blocked is False


def test_guard_allows_front_planned_cluster_when_synthetic_items_render_first(
    tmp_path, monkeypatch,
):
    """A front planned cluster must not be blocked by an unplanned synthetic row."""
    state = {
        "issues": {
            "review::a": {
                "id": "review::a",
                "status": "open",
                "detector": "review",
                "file": "a.py",
                "tier": 1,
                "confidence": "high",
                "summary": "Review issue a",
            },
            "review::b": {
                "id": "review::b",
                "status": "open",
                "detector": "review",
                "file": "b.py",
                "tier": 1,
                "confidence": "high",
                "summary": "Review issue b",
            },
        },
        "scan_count": 5,
    }
    _setup_plan(
        tmp_path,
        monkeypatch,
        ["review::a", "review::b"],
        clusters={
            "planned-review": {
                "name": "planned-review",
                "auto": False,
                "issue_ids": ["review::a", "review::b"],
            },
        },
    )

    import amussis.app.commands.resolve.queue_guard as queue_guard_mod

    monkeypatch.setattr(
        queue_guard_mod,
        "build_work_queue",
        lambda *_args, **_kwargs: {
            "items": [
                {"id": "subjective::contract_coherence", "kind": "subjective_dimension"},
            ]
        },
    )

    blocked = _check_queue_order_guard(state, ["planned-review"], "fixed")
    assert blocked is False


def test_guard_uses_configured_target_to_match_next_packet(
    tmp_path, monkeypatch,
):
    """A lower project target must not make resolve invent a re-review gate."""
    state = _state_with_issues("preceding", "review::a", "review::b")
    _setup_plan(
        tmp_path,
        monkeypatch,
        ["preceding", "review::a", "review::b"],
        clusters={
            "planned-review": {
                "name": "planned-review",
                "auto": False,
                "issue_ids": ["review::a", "review::b"],
            },
        },
    )

    import amussis.app.commands.resolve.queue_guard as queue_guard_mod

    observed_targets = []

    def queue_for_target(_state, *, options):
        target = (options.context.target_strict, options.subjective_threshold)
        observed_targets.append(target)
        if target == (85.0, 85.0):
            return {
                "items": [
                    {"id": "review::a", "kind": "issue"},
                    {"id": "review::b", "kind": "issue"},
                ]
            }
        return {
            "items": [
                {"id": "subjective::contract_coherence", "kind": "subjective_dimension"},
            ]
        }

    monkeypatch.setattr(
        queue_guard_mod,
        "load_config",
        lambda: {"target_strict_score": 85},
    )
    monkeypatch.setattr(queue_guard_mod, "build_work_queue", queue_for_target)

    blocked = _check_queue_order_guard(state, ["planned-review"], "fixed")

    assert blocked is False
    assert observed_targets == [(85.0, 85.0)]


def test_guard_blocks_detector_pattern_that_matches_a_nonfront_item(
    tmp_path, monkeypatch, capsys
):
    """A detector/path pattern must face the same order guard as a literal id.

    ``_resolve_target_ids`` used to collect only literal ids and cluster names,
    so ``plan resolve src/c.py`` resolved a non-front item while the guard saw
    nothing. The resolve path itself matches detector and path patterns, so the
    guard must expand them too.
    """
    state = {
        "work_items": {
            "smells::src/a.py::x": {
                "id": "smells::src/a.py::x",
                "status": "open",
                "detector": "smells",
                "file": "src/a.py",
                "tier": 1,
                "confidence": "high",
                "summary": "x",
            },
            "complexity::src/c.py::y": {
                "id": "complexity::src/c.py::y",
                "status": "open",
                "detector": "complexity",
                "file": "src/c.py",
                "tier": 1,
                "confidence": "high",
                "summary": "y",
            },
        },
        "issues": {},
        "scan_count": 5,
    }
    state["issues"] = state["work_items"]
    _setup_plan(tmp_path, monkeypatch, ["smells::src/a.py::x", "complexity::src/c.py::y"])

    blocked = _check_queue_order_guard(state, ["src/c.py"], "fixed")

    assert blocked is True
    assert "complexity::src/c.py::y" in capsys.readouterr().out


def test_dependency_explanation_does_not_relax_later_resolve_guard(
    tmp_path, monkeypatch, capsys
):
    """A visible predecessor remains informational, not resolve permission."""
    from amussis.engine._work_queue.context import queue_context
    from amussis.engine._work_queue.policy import explain_queue

    state = _state_with_issues("a", "b", "c", "d")
    clusters = {
        "predecessor": {
            "name": "predecessor",
            "issue_ids": ["a", "b"],
            "priority": 1,
            "execution_status": "active",
        },
        "dependent": {
            "name": "dependent",
            "issue_ids": ["c", "d"],
            "depends_on_clusters": ["predecessor"],
            "dependency_order": 2,
            "priority": 1,
            "execution_status": "active",
        },
    }
    plan = empty_plan()
    plan["queue_order"] = ["a", "b", "c", "d"]
    plan["clusters"] = clusters
    save_plan(plan, tmp_path / "plan.json")

    import amussis.engine._plan.persistence as persist_mod

    monkeypatch.setattr(persist_mod.locking, "PLAN_FILE", tmp_path / "plan.json")
    snapshot = queue_context(state, plan=plan, config={}).snapshot
    explanation = explain_queue(snapshot, plan)
    assert "dependent: depends on predecessor" in explanation
    assert "queue order and resolve eligibility are unchanged" in explanation

    assert _check_queue_order_guard(state, ["a"], "fixed") is False
    assert _check_queue_order_guard(state, ["c"], "fixed") is True
    assert "Queue order violation" in capsys.readouterr().out


def _manual_cluster(name: str, members: list[str]) -> dict:
    return {
        "name": name,
        "auto": False,
        "issue_ids": members,
        "execution_status": "active",
        "user_modified": True,
    }


def test_focused_cluster_member_resolves_in_any_order(tmp_path, monkeypatch):
    """With a cluster focused, its members resolve in any order — focus is an
    explicit operator scoping decision."""
    state = _state_with_issues("a", "x1", "x2")
    _setup_plan(
        tmp_path, monkeypatch,
        ["a", "x1", "x2"],
        clusters={"manual/focus-work": _manual_cluster("manual/focus-work", ["x1", "x2"])},
    )
    import amussis.engine._plan.persistence as persist_mod
    plan_file = tmp_path / "plan.json"
    from amussis.engine._plan.persistence import load_plan
    plan = load_plan(plan_file)
    plan["active_cluster"] = "manual/focus-work"
    save_plan(plan, plan_file)

    # x2 sits behind x1 and behind `a` in the queue — blocked without focus,
    # allowed inside the focused cluster.
    assert _check_queue_order_guard(state, ["x2"], "fixed") is False


def test_focus_does_not_exempt_unfocused_items(tmp_path, monkeypatch, capsys):
    """Focus relaxes order only inside the focused cluster."""
    state = _state_with_issues("a", "b", "x1", "x2")
    _setup_plan(
        tmp_path, monkeypatch,
        ["a", "b", "x1", "x2"],
        clusters={"manual/focus-work": _manual_cluster("manual/focus-work", ["x1", "x2"])},
    )
    plan_file = tmp_path / "plan.json"
    from amussis.engine._plan.persistence import load_plan
    plan = load_plan(plan_file)
    plan["active_cluster"] = "manual/focus-work"
    save_plan(plan, plan_file)

    # `b` is outside the focused cluster and behind `a` — still blocked.
    assert _check_queue_order_guard(state, ["b"], "fixed") is True


def test_cluster_cannot_resolve_behind_visible_planned_workflow(
    set_project_root, monkeypatch, capsys
):
    """A served planned workflow row gates a front auto-cluster resolve."""
    from amussis import state as state_mod
    from amussis.app.commands.helpers.command_runtime import CommandRuntime
    from amussis.app.commands.plan.override.resolve_cmd import cmd_plan_resolve
    from amussis.base.exception_sets import PlanGateBlockedError
    from amussis.engine.work_queue import (
        QueueBuildOptions,
        build_execution_queue,
        queue_context,
    )

    root = set_project_root
    monkeypatch.chdir(root)
    state_file = root / ".amussis" / "state.json"
    state = state_mod.empty_state()
    state["scan_count"] = 3
    state["last_scan"] = "2026-03-01T00:00:00+00:00"
    cluster_ids = []
    for name in ("os", "sys", "json"):
        issue = state_mod.make_issue(
            "unused", "a.py", name, tier=1, confidence="high", summary=name
        )
        cluster_ids.append(issue["id"])
        state["work_items"][issue["id"]] = issue
    later = state_mod.make_issue(
        "smells", "b.py", "later", tier=2, confidence="high", summary="later"
    )
    state["work_items"][later["id"]] = later

    plan = empty_plan()
    plan["queue_order"] = ["workflow::communicate-score", *cluster_ids, later["id"]]
    plan["clusters"] = {
        "auto/unused": {
            "name": "auto/unused",
            "auto": True,
            "cluster_key": "auto::unused",
            "issue_ids": cluster_ids,
            "description": "Fix unused imports",
            "action": "amussis autofix unused --dry-run",
            "user_modified": False,
            "execution_status": "active",
        }
    }
    plan["plan_start_scores"] = {"strict": 80.0}
    plan["refresh_state"] = {
        "lifecycle_phase": "plan",
        "postflight_scan_completed_at_scan_count": 3,
    }
    state_mod.save_state(state, state_file)
    save_plan(plan, state_file)

    context = queue_context(state, plan=plan)
    visible = build_execution_queue(
        state,
        options=QueueBuildOptions(
            count=None,
            context=context,
            subjective_threshold=context.target_strict,
        ),
    )["items"]
    assert [item["id"] for item in visible] == ["workflow::communicate-score"]

    runtime = CommandRuntime(
        config={}, state=copy.deepcopy(state), state_path=state_file
    )
    args = argparse.Namespace(
        patterns=["auto/unused"],
        attest="I have actually reviewed this and I am not gaming the score.",
        note="Verified the complete unused-import cluster against its evidence.",
        confirm=False,
        force_resolve=False,
        state=str(state_file),
        lang="python",
        path=str(root),
        exclude=None,
        runtime=runtime,
    )
    with pytest.raises(PlanGateBlockedError) as excinfo:
        cmd_plan_resolve(args)

    assert excinfo.value.exit_code == 3
    assert "Queue order violation" in capsys.readouterr().out
    persisted = state_mod.load_state(state_file)
    assert all(persisted["work_items"][issue_id]["status"] == "open" for issue_id in cluster_ids)
