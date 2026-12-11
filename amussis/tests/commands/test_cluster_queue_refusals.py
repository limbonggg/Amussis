"""Regression tests for cluster-name validation and queue-view coherence.

Pins the queue-coherence fixes:

* an unknown ``--cluster`` is bad input (exit 2), never "no filter";
* a cluster that exists but has no members keeps its empty-view message;
* a hoisted cluster's ``queue_position`` agrees with the emitted order;
* the empty view names the remedy that matches the filter source;
* ``queue["total"]`` is the pre-truncation size, matching the terminal
  ``1 of N`` header.
"""

from __future__ import annotations

import argparse
from types import SimpleNamespace

import pytest

import amussis.app.commands.next.queue_flow as queue_flow_mod
import amussis.app.commands.plan.queue_render as queue_render_mod
from amussis.base.config import ConfigView
from amussis.base.exception_sets import UsageError
from amussis.engine._plan.schema import empty_plan
from amussis.engine._work_queue.plan_order import (
    collapse_clusters,
    filter_cluster_focus,
    stamp_positions,
)

def _issue(issue_id: str, *, detector: str = "smells", status: str = "open") -> dict:
    file_name = issue_id.split("::")[1] if "::" in issue_id else f"{issue_id}.py"
    return {
        "id": issue_id,
        "detector": detector,
        "file": f"src/{file_name}",
        "summary": issue_id,
        "status": status,
        "detail": {},
    }


def _args(**overrides) -> argparse.Namespace:
    base = {
        "count": 1,
        "scope": None,
        "status": "open",
        "group": "item",
        "explain": False,
        "cluster": None,
        "include_skipped": False,
        "output": None,
        "format": "terminal",
    }
    base.update(overrides)
    return argparse.Namespace(**base)


def _state(*issues: dict) -> dict:
    return {
        "issues": {issue["id"]: issue for issue in issues},
        "work_items": {issue["id"]: issue for issue in issues},
        "dimension_scores": {},
        "scan_path": ".",
        "potentials": {},
        "scan_count": 5,
        "last_scan": "2026-01-01T00:00:00Z",
    }


def _plan(*issues: dict, clusters: dict | None = None) -> dict:
    plan = empty_plan()
    plan["queue_order"] = [issue["id"] for issue in issues]
    plan["plan_start_scores"] = {"strict": 75.0}
    plan["refresh_state"]["postflight_scan_completed_at_scan_count"] = 5
    if clusters is not None:
        plan["clusters"] = clusters
    return plan


def test_next_unknown_cluster_raises_usage_error() -> None:
    issues = [_issue(f"smells::src/{name}.py::x") for name in "abc"]
    plan = _plan(*issues)

    with pytest.raises(UsageError, match="typo"):
        queue_flow_mod.build_and_render_execution_queue(
            _args(cluster="typo", count=5),
            _state(*issues),
            ConfigView.from_mapping({}),
            deps=queue_flow_mod.QueueRenderDeps(
                load_plan_fn=lambda: plan,
                write_query_fn=lambda _payload: None,
            ),
        )


def test_plan_queue_unknown_cluster_raises_usage_error(monkeypatch, capsys) -> None:
    plan = _plan()
    monkeypatch.setattr(queue_render_mod, "command_runtime", lambda _a: SimpleNamespace(state={}, config={}, settings=ConfigView.from_mapping({})))
    monkeypatch.setattr(queue_render_mod, "require_issue_inventory", lambda _s: None)
    monkeypatch.setattr(queue_render_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(
        queue_render_mod, "print_triage_guardrail_info", lambda **_kw: print("BANNER")
    )

    with pytest.raises(UsageError, match="typo"):
        queue_render_mod.cmd_plan_queue(
            argparse.Namespace(top=30, cluster="typo", include_skipped=False, sort="priority")
        )
    assert capsys.readouterr().out == ""


def test_plan_queue_stale_focus_is_not_printed(monkeypatch, capsys) -> None:
    """``Focus:`` must not name a cluster the plan no longer carries."""
    issues = [_issue("smells::src/a.py::x")]
    plan = _plan(*issues, clusters={"real": {"issue_ids": [issues[0]["id"]]}})
    plan["active_cluster"] = "ghost"

    monkeypatch.setattr(
        queue_render_mod,
        "command_runtime",
        lambda _a: SimpleNamespace(state=_state(*issues), config={}, settings=ConfigView.from_mapping({})),
    )
    monkeypatch.setattr(queue_render_mod, "require_issue_inventory", lambda _s: None)
    monkeypatch.setattr(queue_render_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(queue_render_mod, "print_triage_guardrail_info", lambda **_kw: None)

    queue_render_mod.cmd_plan_queue(
        argparse.Namespace(top=30, cluster=None, include_skipped=False, sort="priority")
    )
    out = capsys.readouterr().out
    assert "Focus: ghost" not in out


def test_plan_queue_existing_empty_cluster_names_the_filter(monkeypatch, capsys) -> None:
    """``plan queue --cluster <empty>`` must not claim the whole queue is empty."""
    issues = [_issue("smells::src/a.py::x")]
    plan = _plan(*issues, clusters={"empty": {"issue_ids": []}})
    monkeypatch.setattr(
        queue_render_mod,
        "command_runtime",
        lambda _a: SimpleNamespace(state=_state(*issues), config={}, settings=ConfigView.from_mapping({})),
    )
    monkeypatch.setattr(queue_render_mod, "require_issue_inventory", lambda _s: None)
    monkeypatch.setattr(queue_render_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(queue_render_mod, "print_triage_guardrail_info", lambda **_kw: None)

    queue_render_mod.cmd_plan_queue(
        argparse.Namespace(top=30, cluster="empty", include_skipped=False, sort="priority")
    )
    out = capsys.readouterr().out
    assert "No items match cluster 'empty'." in out
    assert "Queue is empty." not in out


def test_plan_queue_focus_line_names_the_applied_filter(monkeypatch, capsys) -> None:
    """``Focus:`` must name the cluster being shown, not a different persisted one."""
    issues = [_issue("smells::src/a.py::x"), _issue("smells::src/b.py::x")]
    plan = _plan(
        *issues,
        clusters={
            "c0": {"issue_ids": [issues[0]["id"]]},
            "c1": {"issue_ids": [issues[1]["id"]]},
        },
    )
    plan["active_cluster"] = "c1"
    monkeypatch.setattr(
        queue_render_mod,
        "command_runtime",
        lambda _a: SimpleNamespace(state=_state(*issues), config={}, settings=ConfigView.from_mapping({})),
    )
    monkeypatch.setattr(queue_render_mod, "require_issue_inventory", lambda _s: None)
    monkeypatch.setattr(queue_render_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(queue_render_mod, "print_triage_guardrail_info", lambda **_kw: None)

    queue_render_mod.cmd_plan_queue(
        argparse.Namespace(top=30, cluster="c0", include_skipped=False, sort="priority")
    )
    out = capsys.readouterr().out
    assert "Focus: c0" in out
    assert "Focus: c1" not in out


def test_plan_queue_tail_carries_triage_state_line_while_pending(
    monkeypatch, capsys
) -> None:
    """``plan queue`` tail must name pending triage, not end on a bare blank."""
    issues = [
        _issue("complexity::src/a.py::x", detector="complexity"),
        _issue("review::new", detector="review"),
    ]
    plan = _plan(*issues)
    plan["epic_triage_meta"] = {"triaged_ids": ["review::old"]}
    all_issues = [*issues, _issue("review::old", detector="review")]
    monkeypatch.setattr(
        queue_render_mod,
        "command_runtime",
        lambda _a: SimpleNamespace(
            state=_state(*all_issues),
            config={},
            settings=ConfigView.from_mapping({}),
        ),
    )
    monkeypatch.setattr(queue_render_mod, "require_issue_inventory", lambda _s: None)
    monkeypatch.setattr(queue_render_mod, "load_plan", lambda: plan)

    queue_render_mod.cmd_plan_queue(
        argparse.Namespace(top=30, cluster=None, include_skipped=False, sort="priority")
    )

    out = capsys.readouterr().out
    assert (
        "Phase: execute \u00b7 triage: pending behind objective backlog "
        "(1 new review item) \u2014 amussis plan triage" in out
    )
    assert out.rstrip().endswith("amussis plan triage")

def test_next_existing_empty_cluster_keeps_empty_message(capsys) -> None:
    issues = [_issue(f"smells::src/{name}.py::x") for name in "abc"]
    plan = _plan(*issues, clusters={"empty": {"issue_ids": []}})

    written: list[dict] = []
    queue_flow_mod.build_and_render_execution_queue(
        _args(cluster="empty", count=5),
        _state(*issues),
        ConfigView.from_mapping({}),
        deps=queue_flow_mod.QueueRenderDeps(
            load_plan_fn=lambda: plan,
            write_query_fn=lambda payload: written.append(payload),
        ),
    )
    out = capsys.readouterr().out
    assert "No items match cluster 'empty'." in out
    assert written[0]["items"] == []


@pytest.mark.parametrize(
    ("cluster", "from_arg", "expected"),
    [
        ("auth", True, "without --cluster"),
        ("auth", False, "plan focus --clear"),
    ],
)
def test_empty_cluster_remedy_matches_filter_source(
    capsys, cluster: str, from_arg: bool, expected: str
) -> None:
    issues = [
        _issue(f"smells::src/{name}.py::x", status=status)
        for name, status in (("a", "fixed"), ("b", "open"))
    ]
    plan = _plan(*issues, clusters={cluster: {"issue_ids": [issues[0]["id"]]}})
    if not from_arg:
        plan["active_cluster"] = cluster

    queue_flow_mod.build_and_render_execution_queue(
        _args(cluster=cluster if from_arg else None, count=5),
        _state(*issues),
        ConfigView.from_mapping({}),
        deps=queue_flow_mod.QueueRenderDeps(
            load_plan_fn=lambda: plan,
            write_query_fn=lambda _payload: None,
        ),
    )
    out = capsys.readouterr().out
    assert "No items match cluster" in out
    assert expected in out


def _subjective_item(item_id: str) -> dict:
    return {
        "id": item_id,
        "kind": "subjective_dimension",
        "detector": "subjective_assessment",
        "file": ".",
        "summary": "Subjective review needed",
        "detail": {"dimension": item_id},
    }


def _clippy_cluster() -> dict:
    return {
        "issue_ids": ["clippy_warning::src/lib.rs::must_use"],
        "auto": True,
        "execution_policy": "planned_only",
        "execution_status": "review",
    }


def test_filter_cluster_focus_never_substitutes_plan_items_for_absent_cluster() -> None:
    """A planned-only cluster with no execution items filters to empty.

    Regression: plan-kind items (subjective reviews) used to pass the
    filter unconditionally, so ``next --cluster auto/clippy_warning``
    rendered the clippy header over subjective items with exit 0.
    """
    plan = _plan(clusters={"auto/clippy_warning": _clippy_cluster()})
    items = [
        _subjective_item("subjective_review::.::abstraction_fitness"),
        _subjective_item("subjective_review::.::ai_generated_debt"),
    ]

    assert filter_cluster_focus(items, plan, "auto/clippy_warning") == []


def test_filter_cluster_focus_keeps_plan_items_beside_present_members() -> None:
    member_id = "smells::src/a.py::x"
    plan = _plan(clusters={"a": {"issue_ids": [member_id]}})
    items = [
        {"id": member_id, "kind": "issue"},
        {"id": "triage::observe", "kind": "workflow_stage"},
        {"id": "smells::src/b.py::y", "kind": "issue"},
    ]

    result = filter_cluster_focus(items, plan, "a")

    assert [item["id"] for item in result] == [member_id, "triage::observe"]


def test_next_planned_only_cluster_drill_renders_truthful_empty(capsys) -> None:
    """``next --cluster <planned-only>`` must not serve other queue items."""
    issues = [_issue(f"smells::src/{name}.py::x") for name in "ab"]
    plan = _plan(*issues, clusters={"auto/clippy_warning": _clippy_cluster()})
    written: list[dict] = []

    def _stub_queue(_state, options=None) -> dict:
        return {
            "items": [_subjective_item("subjective_review::.::abstraction_fitness")],
            "total": 1,
        }

    queue_flow_mod.build_and_render_execution_queue(
        _args(cluster="auto/clippy_warning", count=10),
        _state(*issues),
        ConfigView.from_mapping({}),
        deps=queue_flow_mod.QueueRenderDeps(
            load_plan_fn=lambda: plan,
            write_query_fn=lambda payload: written.append(payload),
            build_work_queue_fn=_stub_queue,
        ),
    )
    out = capsys.readouterr().out

    assert "No items match cluster 'auto/clippy_warning'." in out
    assert "planned-only" in out
    assert "execution queue" in out
    assert "Subjective review needed" not in out
    assert written[0]["items"] == []


def test_next_planned_only_cluster_drill_with_status_keeps_reason(capsys) -> None:
    """Non-open ``--status`` empty view still names why the cluster is absent."""
    issues = [_issue(f"smells::src/{name}.py::x") for name in "ab"]
    plan = _plan(*issues, clusters={"auto/clippy_warning": _clippy_cluster()})
    written: list[dict] = []

    def _stub_queue(_state, options=None) -> dict:
        return {
            "items": [_subjective_item("subjective_review::.::abstraction_fitness")],
            "total": 1,
        }

    queue_flow_mod.build_and_render_execution_queue(
        _args(cluster="auto/clippy_warning", count=10, status="fixed"),
        _state(*issues),
        ConfigView.from_mapping({}),
        deps=queue_flow_mod.QueueRenderDeps(
            load_plan_fn=lambda: plan,
            write_query_fn=lambda payload: written.append(payload),
            build_work_queue_fn=_stub_queue,
        ),
    )
    out = capsys.readouterr().out

    assert "No items match cluster 'auto/clippy_warning' with status 'fixed'." in out
    assert "planned-only" in out
    assert "execution queue" in out
    assert "Subjective review needed" not in out
    assert written[0]["items"] == []


def test_plan_queue_planned_only_cluster_renders_truthful_empty(
    monkeypatch, capsys
) -> None:
    """``plan queue --cluster <planned-only>`` must not serve other items."""
    issues = [_issue("smells::src/a.py::x")]
    plan = _plan(*issues, clusters={"auto/clippy_warning": _clippy_cluster()})
    monkeypatch.setattr(
        queue_render_mod,
        "command_runtime",
        lambda _a: SimpleNamespace(state=_state(*issues), config={}, settings=ConfigView.from_mapping({})),
    )
    monkeypatch.setattr(queue_render_mod, "require_issue_inventory", lambda _s: None)
    monkeypatch.setattr(queue_render_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(queue_render_mod, "print_triage_guardrail_info", lambda **_kw: None)
    monkeypatch.setattr(
        queue_render_mod,
        "build_execution_queue",
        lambda _state, options=None: {
            "items": [_subjective_item("subjective_review::.::abstraction_fitness")],
            "new_ids": set(),
        },
    )

    queue_render_mod.cmd_plan_queue(
        argparse.Namespace(
            top=30, cluster="auto/clippy_warning", include_skipped=False, sort="priority"
        )
    )
    out = capsys.readouterr().out

    assert "No items match cluster 'auto/clippy_warning'." in out
    assert "planned-only" in out
    assert "execution queue" in out
    assert "Subjective review needed" not in out


def test_next_json_total_is_pre_truncation_size(capsys) -> None:
    issues = [_issue(f"smells::src/{name}.py::x") for name in "abcde"]
    plan = _plan(*issues)

    written: list[dict] = []
    queue_flow_mod.build_and_render_execution_queue(
        _args(count=1),
        _state(*issues),
        ConfigView.from_mapping({}),
        deps=queue_flow_mod.QueueRenderDeps(
            load_plan_fn=lambda: plan,
            write_query_fn=lambda payload: written.append(payload),
        ),
    )
    out = capsys.readouterr().out
    assert len(written[0]["items"]) == 1
    assert written[0]["queue"]["total"] == 5
    assert written[0]["queue"]["shown_total"] == 1
    assert "1 of 5" in out


def test_collapsed_cluster_positions_match_emitted_order() -> None:
    items = [
        {"id": "g1", "kind": "issue", "tier": 1, "detector": "unused", "confidence": "high", "detail": {}},
        {"id": "g2", "kind": "issue", "tier": 1, "detector": "unused", "confidence": "high", "detail": {}},
        {"id": "s1", "kind": "issue", "tier": 1, "detector": "unused", "confidence": "high", "detail": {}},
        {"id": "other", "kind": "issue", "tier": 2, "detector": "structural", "confidence": "medium", "detail": {}},
    ]
    plan = {
        "queue_order": ["g1", "g2", "s1", "other"],
        "clusters": {
            "late-group": {"name": "late-group", "auto": False, "issue_ids": ["g1", "g2"], "priority": 9},
            "first-single": {"name": "first-single", "auto": False, "issue_ids": ["s1"], "priority": 1},
        },
    }
    stamp_positions(items, plan)
    collapsed = collapse_clusters(items, plan)

    assert [item["id"] for item in collapsed] == ["s1", "late-group", "other"]
    assert [item["queue_position"] for item in collapsed] == [1, 2, 3]

def test_next_json_cluster_position_matches_emitted_order() -> None:
    """The serialized ``queue_position`` agrees with the emitted order.

    A hoisted cluster meta-item used to carry the pre-collapse position of its
    first member (or none at all), so the JSON positions read 3,1,... while the
    items were emitted 1,2,...
    """
    issues = [
        _issue("g1", detector="unused"),
        _issue("g2", detector="unused"),
        _issue("s1", detector="unused"),
        _issue("other", detector="structural"),
    ]
    for index, issue in enumerate(issues):
        issue["tier"] = 2 if issue["id"] == "other" else 1
    plan = _plan(
        *issues,
        clusters={
            "late-group": {"name": "late-group", "auto": False, "issue_ids": ["g1", "g2"], "priority": 9},
            "first-single": {"name": "first-single", "auto": False, "issue_ids": ["s1"], "priority": 1},
        },
    )

    written: list[dict] = []
    queue_flow_mod.build_and_render_execution_queue(
        _args(count=10),
        _state(*issues),
        ConfigView.from_mapping({}),
        deps=queue_flow_mod.QueueRenderDeps(
            load_plan_fn=lambda: plan,
            write_query_fn=lambda payload: written.append(payload),
        ),
    )
    emitted = [item["id"] for item in written[0]["items"]]
    assert emitted == ["s1", "late-group", "other"]
    assert [item.get("queue_position") for item in written[0]["items"]] == [1, 2, 3]

@pytest.mark.parametrize(("count", "expected_header"), [(10, "Queue: 5 items"), (2, "Queue: 2 of 5 items")])
def test_focused_cluster_header_counts_the_cluster_not_the_queue(
    capsys, count: int, expected_header: str
) -> None:
    """A drill-in header names the cluster's size, not the whole queue's.

    ``display_total`` falls back to the whole-queue count when no persisted
    focus is set, so ``next --cluster c0 --count 10`` printed "5 of 9" above a
    view that holds exactly five items.
    """
    issues = [_issue(f"unused::src/m{index}.py::X") for index in range(25)]
    ids = [issue["id"] for issue in issues]
    plan = _plan(
        *issues,
        clusters={f"c{k}": {"issue_ids": ids[k * 5 : (k + 1) * 5]} for k in range(4)},
    )

    written: list[dict] = []
    queue_flow_mod.build_and_render_execution_queue(
        _args(cluster="c0", count=count),
        _state(*issues),
        ConfigView.from_mapping({}),
        deps=queue_flow_mod.QueueRenderDeps(
            load_plan_fn=lambda: plan,
            write_query_fn=lambda payload: written.append(payload),
        ),
    )
    out = capsys.readouterr().out
    assert expected_header in out
    assert "of 9" not in out
    assert "Queue: 9 items" not in out
    assert "Queue: 5 items (5 planned)" in out
    assert written[0]["queue"]["total"] == 5

def test_backlog_does_not_apply_a_cluster_focus(capsys) -> None:
    """``backlog`` never filters by cluster, so it must not render a drill.

    A persisted ``active_cluster`` used to reach ``render_terminal_items`` as a
    cluster filter even though the backlog view did not apply it, producing
    compact one-line items with no header and a ``filters.cluster`` echo for a
    filter that was never applied.
    """
    issues = [_issue(f"unused::src/m{index}.py::X") for index in range(5)]
    ids = [issue["id"] for issue in issues]
    plan = _plan(*issues, clusters={"c0": {"issue_ids": ids[:2]}})
    plan["active_cluster"] = "c0"

    written: list[dict] = []
    queue_flow_mod.build_and_render_backlog_queue(
        _args(count=5),
        _state(*issues),
        ConfigView.from_mapping({}),
        deps=queue_flow_mod.QueueRenderDeps(
            load_plan_fn=lambda: plan,
            write_query_fn=lambda payload: written.append(payload),
        ),
    )
    out = capsys.readouterr().out
    assert "Cluster: c0" not in out
    assert "Back to full queue" not in out
    assert "cluster" not in written[0]["queue"].get("filters", {})
