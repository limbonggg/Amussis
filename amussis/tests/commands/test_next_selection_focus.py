"""Selection-derived focus for ``next``: footer and cluster drill header.

Both surfaces used to re-read the plan's persisted ``active_cluster`` instead
of the focus the command had already resolved from ``--cluster`` / ``--scope``.
That produced a stale footer (``next --cluster b`` said ``Focus: a``) and a
drill header that could claim ``2 of 1 remaining`` for a scoped non-member.
"""

from __future__ import annotations

import argparse

import amussis.app.commands.next.queue_flow as queue_flow_mod
from amussis.base.config import ConfigView
from amussis.engine._plan.schema import empty_plan


def _issue(issue_id: str, *, file: str) -> dict:
    return {
        "id": issue_id,
        "detector": "smells",
        "file": file,
        "summary": issue_id,
        "status": "open",
        "detail": {},
    }


def _args(**overrides) -> argparse.Namespace:
    base = {
        "count": 10,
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


def _run(plan: dict, state: dict, **overrides) -> str:
    queue_flow_mod.build_and_render_execution_queue(
        _args(**overrides),
        state,
        ConfigView.from_mapping({}),
        deps=queue_flow_mod.QueueRenderDeps(
            load_plan_fn=lambda: plan,
            write_query_fn=lambda _payload: None,
        ),
    )
    return ""


def test_footer_focus_follows_explicit_cluster(capsys) -> None:
    """``next --cluster b`` must report ``b``, not the plan's ``active_cluster``."""
    issues = [
        _issue("smells::src/a.py::one", file="src/a.py"),
        _issue("smells::src/b.py::one", file="src/b.py"),
        _issue("smells::src/b.py::two", file="src/b.py"),
    ]
    plan = _plan(
        *issues,
        clusters={
            "a": {"issue_ids": [issues[0]["id"]]},
            "b": {"issue_ids": [issues[1]["id"], issues[2]["id"]]},
        },
    )
    plan["active_cluster"] = "a"
    _run(plan, _state(*issues), cluster="b")

    out = capsys.readouterr().out
    assert "Focus: `b` — 2/2 items remaining" in out
    assert "Focus: `a`" not in out
    assert "Cluster details: `amussis next --cluster b" in out
    # ``b`` was selected ephemerally via --cluster: nothing plan-persisted
    # exists to "unfocus", and `plan focus --clear` would clear a *different*
    # cluster's focus without leaving this drill-in.
    assert "plan focus --clear" not in out


def test_footer_does_not_report_plan_focus_for_scope(capsys) -> None:
    """A ``--scope`` selection has no cluster focus, so the footer must be silent.

    The plan's active cluster is not the selected focus; reporting it here is
    the same stale-state claim that produced the impossible drill header.
    """
    issues = [
        _issue("smells::src/a.py::one", file="src/a.py"),
        _issue("smells::src/b.py::one", file="src/b.py"),
        _issue("smells::src/b.py::two", file="src/b.py"),
    ]
    plan = _plan(
        *issues,
        clusters={"a": {"issue_ids": [issues[0]["id"]]}},
    )
    plan["active_cluster"] = "a"
    _run(plan, _state(*issues), scope="src/b.py")

    out = capsys.readouterr().out
    # The denominator is the scoped pre-slice total, not the unscoped plan
    # queue: with no --count truncation there is no "of M" at all.
    assert "Queue: 2 items" in out
    assert "Queue: 2 of 3 items" not in out
    assert "Focus:" not in out
    assert "Cluster: a" not in out
    assert "2 of 1 remaining" not in out
    assert "[2/2] [medium]" not in out


def test_plain_next_keeps_resolved_active_cluster_drill(capsys) -> None:
    """With no argument the resolved focus is the plan's active cluster."""
    issues = [
        _issue("smells::src/a.py::one", file="src/a.py"),
        _issue("smells::src/a.py::two", file="src/a.py"),
    ]
    plan = _plan(
        *issues,
        clusters={"a": {"issue_ids": [issue["id"] for issue in issues]}},
    )
    plan["active_cluster"] = "a"
    _run(plan, _state(*issues))

    out = capsys.readouterr().out
    assert "Cluster: a (2 of 2 remaining)" in out
    assert "Focus: `a`" in out
    assert "of 1 remaining" not in out
    # The plan's focus is real here, so the unfocus remedy is correct.
    assert "plan focus --clear" in out


def test_explicit_cluster_drill_counts_its_own_members(capsys) -> None:
    """``--cluster b`` drills the selected cluster, member count >= position."""
    issues = [
        _issue("smells::src/a.py::one", file="src/a.py"),
        _issue("smells::src/b.py::one", file="src/b.py"),
        _issue("smells::src/b.py::two", file="src/b.py"),
    ]
    plan = _plan(
        *issues,
        clusters={
            "a": {"issue_ids": [issues[0]["id"]]},
            "b": {"issue_ids": [issues[1]["id"], issues[2]["id"]]},
        },
    )
    plan["active_cluster"] = "a"
    _run(plan, _state(*issues), cluster="b")

    out = capsys.readouterr().out
    assert "Cluster: b (2 of 2 remaining)" in out
    assert "Cluster: a" not in out


def test_explicit_cluster_matching_active_keeps_unfocus_remedy(capsys) -> None:
    """``--cluster a`` where ``a`` *is* the plan focus is not ephemeral.

    Dropping the flag would not leave the drill — plain ``next`` resolves the
    same active cluster — so the ``plan focus --clear`` remedy stays correct
    here even though the user typed ``--cluster``.
    """
    issues = [
        _issue("smells::src/a.py::one", file="src/a.py"),
        _issue("smells::src/a.py::two", file="src/a.py"),
    ]
    plan = _plan(
        *issues,
        clusters={"a": {"issue_ids": [issue["id"] for issue in issues]}},
    )
    plan["active_cluster"] = "a"
    _run(plan, _state(*issues), cluster="a")

    out = capsys.readouterr().out
    assert "Focus: `a`" in out
    assert "plan focus --clear" in out
