"""Tests for unified move — clusters, issues, and mixes."""

from __future__ import annotations

import pytest

from amussis.app.commands.plan.shared.patterns import resolve_ids_from_patterns
from amussis.app.commands.plan.reorder_handlers import resolve_target
from amussis.base.exception_sets import EXIT_USAGE, UsageError
from amussis.engine._plan.operations.queue import move_items
from amussis.engine._plan.schema import empty_plan

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _plan_with_queue(*ids: str) -> dict:
    plan = empty_plan()
    plan["queue_order"] = list(ids)
    return plan


def _state_with_issues(*ids: str, status: str = "open") -> dict:
    issues = {}
    for fid in ids:
        parts = fid.split("::")
        detector = parts[0] if len(parts) > 1 else "test"
        issues[fid] = {
            "id": fid,
            "status": status,
            "detector": detector,
            "file": "test.py",
            "tier": 1,
            "confidence": "high",
            "summary": f"Issue {fid}",
        }
    return {"issues": issues, "scan_count": 5}


# ---------------------------------------------------------------------------
# resolve_ids_from_patterns — cluster-name fallback
# ---------------------------------------------------------------------------

def test_resolve_cluster_name_to_member_ids():
    """Pattern 'my-cluster' expands to cluster members."""
    plan = _plan_with_queue("a", "b", "c")
    plan["clusters"] = {
        "my-cluster": {"issue_ids": ["a", "b"]},
    }
    state = _state_with_issues("a", "b", "c")

    result = resolve_ids_from_patterns(state, ["my-cluster"], plan=plan)
    assert result == ["a", "b"]


def test_resolve_cluster_name_with_only_step_refs_returns_empty():
    """Step refs are traceability metadata, not membership — cluster resolves empty."""
    plan = _plan_with_queue("a", "b", "c")
    plan["clusters"] = {
        "my-cluster": {
            "action_steps": [
                {"title": "Refs", "issue_refs": ["a", "b"]},
                {"title": "Deduped refs", "issue_refs": ["b", " ", "c"]},
            ]
        },
    }
    state = _state_with_issues("a", "b", "c")

    result = resolve_ids_from_patterns(state, ["my-cluster"], plan=plan)
    assert result == []


def test_resolve_mix_of_cluster_and_issue():
    """Cluster name + issue pattern resolve together."""
    plan = _plan_with_queue("a", "b", "c")
    plan["clusters"] = {
        "my-cluster": {"issue_ids": ["a"]},
    }
    state = _state_with_issues("a", "b", "c")

    result = resolve_ids_from_patterns(state, ["my-cluster", "c"], plan=plan)
    # "my-cluster" → ["a"], "c" → exact match on issue ID "c"
    assert "a" in result
    assert "c" in result
    assert len(result) == 2


def test_resolve_cluster_deduplicates():
    """Issue in both a cluster and a pattern isn't doubled."""
    plan = _plan_with_queue("a", "b", "c")
    plan["clusters"] = {
        "my-cluster": {"issue_ids": ["a", "b"]},
    }
    state = _state_with_issues("a", "b", "c")

    # "a" matches as a issue ID, "my-cluster" expands to [a, b]
    result = resolve_ids_from_patterns(state, ["a", "my-cluster"], plan=plan)
    # "a" from direct match, "b" from cluster (no dup of "a")
    assert result == ["a", "b"]


def test_issue_pattern_priority_over_cluster_name():
    """Detector match wins over same-named cluster."""
    plan = _plan_with_queue("review::file.py::naming", "other::x")
    plan["clusters"] = {
        "review": {"issue_ids": ["other::x"]},
    }
    # "review" detector matches the issue
    state = _state_with_issues("review::file.py::naming", "other::x")

    result = resolve_ids_from_patterns(state, ["review"], plan=plan)
    # Should match the detector "review", not the cluster named "review"
    assert "review::file.py::naming" in result
    # "other::x" should NOT be included (cluster fallback not triggered)
    assert "other::x" not in result


# ---------------------------------------------------------------------------
# resolve_target — cluster name as before/after target
# ---------------------------------------------------------------------------

def test_before_cluster_target():
    """`before my-cluster` resolves to first member in queue order."""
    plan = _plan_with_queue("x", "a", "b", "y")
    plan["clusters"] = {
        "my-cluster": {"issue_ids": ["a", "b"]},
    }

    resolved = resolve_target(plan, "my-cluster", "before")
    assert resolved == "a"


def test_after_cluster_target():
    """`after my-cluster` resolves to last member in queue order."""
    plan = _plan_with_queue("x", "a", "b", "y")
    plan["clusters"] = {
        "my-cluster": {"issue_ids": ["a", "b"]},
    }

    resolved = resolve_target(plan, "my-cluster", "after")
    assert resolved == "b"


def testresolve_target_non_cluster_passthrough():
    """Non-cluster target is returned unchanged."""
    plan = _plan_with_queue("a", "b")
    plan["clusters"] = {}

    assert resolve_target(plan, "b", "before") == "b"
    assert resolve_target(plan, None, "before") is None


def testresolve_target_empty_cluster():
    """Empty cluster target is returned unchanged."""
    plan = _plan_with_queue("a", "b")
    plan["clusters"] = {"empty": {"issue_ids": []}}

    assert resolve_target(plan, "empty", "before") == "empty"


def testresolve_target_with_only_step_refs_falls_back_to_cluster_name():
    """Step refs are not membership — empty cluster falls back to cluster name."""
    plan = _plan_with_queue("x", "a", "b", "y")
    plan["clusters"] = {
        "steps-only": {
            "action_steps": [{"title": "Tracked refs", "issue_refs": ["a", "b"]}],
        }
    }

    assert resolve_target(plan, "steps-only", "before") == "steps-only"
    assert resolve_target(plan, "steps-only", "after") == "steps-only"


def test_resolve_target_cluster_with_no_queued_members_refuses() -> None:
    """A cluster whose members are all outside queue_order cannot anchor a
    before/after move — resolve_target must refuse instead of returning a
    member id that move_items would silently resolve to index 0/len."""
    plan = _plan_with_queue("a", "b")
    plan["clusters"] = {"my-cluster": {"issue_ids": ["x", "y"]}}

    for position in ("before", "after"):
        with pytest.raises(
            UsageError, match="'my-cluster' is not in the queue"
        ) as excinfo:
            resolve_target(plan, "my-cluster", position)
        assert excinfo.value.exit_code == EXIT_USAGE


def test_resolve_target_unqueued_cluster_passthrough_for_other_positions() -> None:
    """top/bottom ignore the resolved target — the member-id passthrough stays."""
    plan = _plan_with_queue("a", "b")
    plan["clusters"] = {"my-cluster": {"issue_ids": ["x", "y"]}}
    assert resolve_target(plan, "my-cluster", "top") == "x"


# ---------------------------------------------------------------------------
# Multi-cluster move — collects all members, moves as one batch
# ---------------------------------------------------------------------------

def test_multi_cluster_move():
    """Moving 2 cluster names moves all members as one batch."""
    plan = _plan_with_queue("a", "b", "c", "d", "e")
    plan["clusters"] = {
        "c1": {"issue_ids": ["a", "b"]},
        "c2": {"issue_ids": ["d", "e"]},
    }

    # Collect all member IDs from both clusters
    seen: set[str] = set()
    all_ids: list[str] = []
    for name in ["c1", "c2"]:
        for fid in plan["clusters"][name].get("issue_ids", []):
            if fid not in seen:
                seen.add(fid)
                all_ids.append(fid)

    assert all_ids == ["a", "b", "d", "e"]

    # Move to bottom
    count = move_items(plan, all_ids, "bottom")
    assert count == 4
    # "c" should be first (only non-moved item), then the moved items
    assert plan["queue_order"] == ["c", "a", "b", "d", "e"]


# ---------------------------------------------------------------------------
# move_items — up/down offset resolution
# ---------------------------------------------------------------------------

def test_move_items_down_one_shifts_one_slot() -> None:
    """`down -t 1` moves the item one slot toward the bottom — the anchor is
    the position the id occupied before it was stripped from the order."""
    plan = _plan_with_queue("A", "X", "B", "C", "D")
    assert move_items(plan, ["X"], "down", offset=1) == 1
    assert plan["queue_order"] == ["A", "B", "X", "C", "D"]


def test_move_items_up_one_shifts_one_slot() -> None:
    plan = _plan_with_queue("A", "B", "X", "C", "D")
    assert move_items(plan, ["X"], "up", offset=1) == 1
    assert plan["queue_order"] == ["A", "X", "B", "C", "D"]


def test_move_items_up_down_clamp_at_queue_edges() -> None:
    """Offsets past an edge clamp, matching the existing max/min convention."""
    plan = _plan_with_queue("A", "B", "X", "C", "D")
    move_items(plan, ["X"], "up", offset=99)
    assert plan["queue_order"] == ["X", "A", "B", "C", "D"]

    plan = _plan_with_queue("A", "B", "X", "C", "D")
    move_items(plan, ["X"], "down", offset=99)
    assert plan["queue_order"] == ["A", "B", "C", "D", "X"]


def test_move_items_up_down_at_edge_is_noop() -> None:
    plan = _plan_with_queue("X", "A", "B")
    move_items(plan, ["X"], "up", offset=1)
    assert plan["queue_order"] == ["X", "A", "B"]

    plan = _plan_with_queue("A", "B", "X")
    move_items(plan, ["X"], "down", offset=1)
    assert plan["queue_order"] == ["A", "B", "X"]


def test_move_items_up_down_when_id_not_in_queue() -> None:
    """Anchor id absent from queue_order keeps the historical fallback:
    `down` appends, `up` lands offset-from-the-end."""
    plan = _plan_with_queue("A", "B", "C")
    move_items(plan, ["X"], "down", offset=1)
    assert plan["queue_order"] == ["A", "B", "C", "X"]

    plan = _plan_with_queue("A", "B", "C")
    move_items(plan, ["X"], "up", offset=1)
    assert plan["queue_order"] == ["A", "B", "X", "C"]


def test_move_items_down_offsets_moving_block_as_unit() -> None:
    """The block anchors on issue_ids[0]'s original queue position and is
    re-inserted in issue_ids order."""
    plan = _plan_with_queue("A", "Y", "X", "B")
    move_items(plan, ["X", "Y"], "down", offset=1)
    assert plan["queue_order"] == ["A", "B", "X", "Y"]
