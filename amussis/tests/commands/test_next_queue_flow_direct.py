"""Direct tests for next queue flow helpers."""

from __future__ import annotations

import argparse
import json
from types import SimpleNamespace

import pytest

import amussis.app.commands.next.queue_flow as queue_flow_mod
from amussis.base.config import ConfigView
from amussis.engine._plan.schema.constants import WORKFLOW_RUN_SCAN_ID
from amussis.engine._plan.schema import empty_plan
from amussis.engine._work_queue.models import QueueBuildOptions
from amussis.engine._work_queue.plan_policy import build_execution_queue
from amussis.engine.work_queue import cluster_dependency_warnings


def _args(**overrides):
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


def _issue(
    issue_id: str,
    *,
    detector: str = "smells",
    file: str = "src/a.py",
    summary: str | None = None,
) -> dict:
    return {
        "id": issue_id,
        "detector": detector,
        "file": file,
        "tier": 3,
        "confidence": "medium",
        "summary": summary or issue_id,
        "status": "open",
        "detail": {},
    }


def test_build_next_payload_includes_scores_and_subjective_rows(monkeypatch) -> None:
    monkeypatch.setattr(
        queue_flow_mod,
        "measured_score_snapshot",
        lambda _state: SimpleNamespace(overall=91.0, objective=93.5, strict=90.2),
    )
    monkeypatch.setattr(
        queue_flow_mod,
        "scorecard_dimensions_payload",
        lambda *_a, **_k: [
            {"name": "Test health", "subjective": False},
            {"name": "Naming quality", "subjective": True},
        ],
    )
    monkeypatch.setattr(
        queue_flow_mod.next_output_mod,
        "build_query_payload",
        lambda *_a, **_k: {"command": "next"},
    )

    payload = queue_flow_mod._build_next_payload(
        queue={"items": []},
        items=[],
        state={},
        narrative={},
        plan_data=None,
    )

    assert payload["command"] == "next"
    assert payload["overall_score"] == 91.0
    assert payload["objective_score"] == 93.5
    assert payload["strict_score"] == 90.2
    assert len(payload["scorecard_dimensions"]) == 2
    assert payload["scorecard_dimensions"][0]["name"] == "Test health"
    assert payload["scorecard_dimensions"][1]["name"] == "Naming quality"
    assert payload["subjective_measures"] == [
        {"name": "Naming quality", "subjective": True}
    ]


def test_emit_requested_output_supports_json_and_markdown(capsys) -> None:
    payload = {"command": "next", "items": []}
    items = [
        {
            "id": "smells::a.py::x",
            "kind": "issue",
            "confidence": "medium",
            "summary": "Fix x",
            "primary_command": "amussis plan resolve x",
        }
    ]

    json_opts = queue_flow_mod.NextOptions(output_file=None, output_format="json")
    assert queue_flow_mod._emit_requested_output(json_opts, payload, items) is True
    json_out = capsys.readouterr().out
    assert '"command": "next"' in json_out
    assert '"items": []' in json_out

    md_opts = queue_flow_mod.NextOptions(output_file=None, output_format="md")
    assert queue_flow_mod._emit_requested_output(md_opts, payload, items) is True
    md_out = capsys.readouterr().out
    assert "# Amussis Execution Queue" in md_out
    assert "| issue | medium | Fix x | amussis plan resolve x |" in md_out


@pytest.mark.parametrize(
    ("command_name", "heading"),
    [("next", "# Amussis Execution Queue"), ("backlog", "# Amussis Backlog")],
)
def test_output_file_honours_the_markdown_format(
    tmp_path, command_name: str, heading: str
) -> None:
    """``--format md --output F`` wrote JSON.

    The file branch ran before the format was consulted, so the combination the
    help text advertises produced a JSON document under a ``.md`` name.
    """
    payload = {"command": command_name, "items": []}
    items = [
        {
            "id": "smells::a.py::x",
            "kind": "issue",
            "confidence": "medium",
            "summary": "Fix x",
            "primary_command": "amussis plan resolve x",
        }
    ]
    destination = tmp_path / "queue.md"
    opts = queue_flow_mod.NextOptions(output_file=str(destination), output_format="md")

    assert (
        queue_flow_mod._emit_requested_output(
            opts, payload, items, command_name=command_name
        )
        is True
    )

    written = destination.read_text(encoding="utf-8")
    assert written.startswith(heading)
    assert "| issue | medium | Fix x | amussis plan resolve x |" in written
    assert not written.lstrip().startswith("{")

def test_output_file_keeps_json_for_json_and_terminal_formats(tmp_path) -> None:
    """The JSON artifact is unchanged for ``--format json`` and ``terminal``."""
    payload = {"command": "next", "items": []}

    for output_format in ("json", "terminal"):
        destination = tmp_path / f"queue-{output_format}.json"
        opts = queue_flow_mod.NextOptions(
            output_file=str(destination), output_format=output_format
        )

        assert queue_flow_mod._emit_requested_output(opts, payload, []) is True
        assert json.loads(destination.read_text(encoding="utf-8")) == payload

def test_emit_requested_output_raises_when_output_file_write_fails(monkeypatch) -> None:
    opts = queue_flow_mod.NextOptions(output_file="out.json", output_format="terminal")
    monkeypatch.setattr(
        queue_flow_mod.next_output_mod,
        "write_output_file",
        lambda *_a, **_k: False,
    )

    with pytest.raises(queue_flow_mod.CommandError):
        queue_flow_mod._emit_requested_output(opts, payload={}, items=[])


def test_write_next_payload_adds_guardrail_warnings(monkeypatch) -> None:
    written: list[dict] = []
    monkeypatch.setattr(
        queue_flow_mod,
        "_build_next_payload",
        lambda **_k: {"command": "next", "items": []},
    )

    payload = queue_flow_mod._write_next_payload(
        queue={"items": []},
        items=[],
        state={},
        narrative={},
        plan_data=None,
        guardrail_warnings=["triage pending"],
        write_query_fn=lambda data: written.append(data),
        command_name="next",
    )

    assert payload["command"] == "next"
    assert payload["items"] == []
    assert payload["warnings"] == ["triage pending"]
    assert written == [payload]


def test_build_and_render_execution_queue_renders_real_issue_and_payload(capsys) -> None:
    written: list[dict] = []
    item = {
        "id": "smells::a.py::x",
        "detector": "smells",
        "file": "a.py",
        "summary": "Fix x",
        "primary_command": 'amussis plan resolve "smells::a.py::x" --note "fixed" --confirm',
    }

    def _build_queue(_state, *, options):
        assert options.context is not None
        assert options.status == "open"
        assert options.include_subjective is True
        return {"items": [item], "total": 1}

    queue_flow_mod.build_and_render_execution_queue(
        _args(),
        state={
            "issues": {"x": {"status": "open"}},
            "dimension_scores": {},
            "scan_path": ".",
            "potentials": {},
            "scan_count": 0,
        },
        config=ConfigView.from_mapping({}),
        deps=queue_flow_mod.QueueRenderDeps(
            resolve_lang_fn=lambda _args: SimpleNamespace(name="python"),
            load_plan_fn=lambda: {},
            build_work_queue_fn=_build_queue,
            write_query_fn=lambda payload: written.append(payload),
        ),
    )

    out = capsys.readouterr().out
    assert "Queue: 1 item" in out
    assert "Fix x" in out
    assert "Resolve with:" in out
    assert "amussis plan resolve smells::a.py::x" in out
    assert "Start planning: `amussis plan`" in out
    assert written[0]["command"] == "next"
    assert written[0]["queue"]["mode"] == "execution"
    assert written[0]["items"][0]["summary"] == "Fix x"
    assert written[0]["items"][0]["file"] == "a.py"


def test_build_and_render_execution_queue_uses_real_execution_policy(capsys) -> None:
    written: list[dict] = []
    planned = _issue(
        "smells::src/a.py::planned",
        summary="Planned issue",
    )
    unplanned = _issue(
        "smells::src/b.py::unplanned",
        file="src/b.py",
        summary="Unplanned issue",
    )
    plan = empty_plan()
    plan["queue_order"] = [planned["id"]]

    queue_flow_mod.build_and_render_execution_queue(
        _args(),
        state={
            "issues": {
                planned["id"]: planned,
                unplanned["id"]: unplanned,
            },
            "dimension_scores": {},
            "scan_path": ".",
            "potentials": {},
            "scan_count": 0,
        },
        config=ConfigView.from_mapping({}),
        deps=queue_flow_mod.QueueRenderDeps(
            resolve_lang_fn=lambda _args: SimpleNamespace(name="python"),
            load_plan_fn=lambda: plan,
            write_query_fn=lambda payload: written.append(payload),
        ),
    )

    out = capsys.readouterr().out
    assert "Planned issue" in out
    assert "Unplanned issue" not in out
    assert written[0]["items"][0]["id"] == planned["id"]
    assert written[0]["items"][0]["summary"] == "Planned issue"
    assert written[0]["plan"]["active"] is True
    assert written[0]["plan"]["total_ordered"] == 1


@pytest.mark.parametrize("count", [1, 3])
def test_next_keeps_singleton_prerequisites_before_a_manual_cluster(count, capsys) -> None:
    written: list[dict] = []
    issues = [_issue(f"smells::src/a.py::{name}") for name in ["target", "billing", "n1", "n2"]]
    plan = empty_plan()
    plan["queue_order"] = [issue["id"] for issue in issues]
    plan["clusters"] = {
        "native-records": {
            "auto": False,
            "issue_ids": [issue["id"] for issue in issues[2:]],
            "depends_on_clusters": ["billing"],
        },
        "billing": {"auto": False, "issue_ids": [issues[1]["id"]]},
        "target": {"auto": False, "issue_ids": [issues[0]["id"]]},
    }

    queue_flow_mod.build_and_render_execution_queue(
        _args(count=count),
        state={
            "issues": {issue["id"]: issue for issue in issues},
            "dimension_scores": {},
            "scan_path": ".",
            "potentials": {},
            "scan_count": 0,
        },
        config=ConfigView.from_mapping({}),
        deps=queue_flow_mod.QueueRenderDeps(
            resolve_lang_fn=lambda _args: SimpleNamespace(name="python"),
            load_plan_fn=lambda: plan,
            write_query_fn=lambda payload: written.append(payload),
        ),
    )

    capsys.readouterr()
    expected = [issues[0]["id"], issues[1]["id"], "native-records"]
    assert [item["id"] for item in written[0]["items"]] == expected[:count]
    if count == 3:
        assert written[0]["items"][2]["member_count"] == 2


def test_build_and_render_backlog_queue_uses_real_backlog_policy(capsys) -> None:
    # Queue-owned (non-judgment) fixtures: judgment findings are
    # execution-by-default (see executable_objective_ids), so an
    # unplanned smells issue is execution work now, never backlog.
    # The backlog policy distinction — planned hidden, unplanned shown —
    # is pinned here on auto_queue work whose execution signal is
    # queue membership.
    written: list[dict] = []
    planned = _issue(
        "unused::src/a.py::planned",
        detector="unused",
        summary="Planned issue",
    )
    unplanned = _issue(
        "unused::src/b.py::unplanned",
        detector="unused",
        file="src/b.py",
        summary="Unplanned issue",
    )
    plan = empty_plan()
    plan["queue_order"] = [planned["id"]]

    queue_flow_mod.build_and_render_backlog_queue(
        _args(),
        state={
            "issues": {
                planned["id"]: planned,
                unplanned["id"]: unplanned,
            },
            "dimension_scores": {},
            "scan_path": ".",
            "potentials": {},
            "scan_count": 0,
        },
        config=ConfigView.from_mapping({}),
        deps=queue_flow_mod.QueueRenderDeps(
            resolve_lang_fn=lambda _args: SimpleNamespace(name="python"),
            load_plan_fn=lambda: plan,
            build_work_queue_fn=queue_flow_mod.build_backlog_queue,
            write_query_fn=lambda payload: written.append(payload),
        ),
    )

    out = capsys.readouterr().out
    assert "Unplanned issue" in out
    assert "Planned issue" not in out
    assert written[0]["items"][0]["id"] == unplanned["id"]


def test_build_and_render_backlog_queue_reports_empty_scope(capsys) -> None:
    planned = _issue(
        "smells::src/a.py::planned",
        summary="Planned issue",
    )
    unplanned = _issue(
        "unused::src/b.py::unplanned",
        detector="unused",
        file="src/b.py",
        summary="Unplanned issue",
    )
    plan = empty_plan()
    plan["queue_order"] = [planned["id"]]

    written: list[dict] = []
    queue_flow_mod.build_and_render_backlog_queue(
        _args(scope="missing"),
        state={
            "issues": {
                planned["id"]: planned,
                unplanned["id"]: unplanned,
            },
            "dimension_scores": {},
            "scan_path": ".",
            "potentials": {},
            "scan_count": 0,
        },
        config=ConfigView.from_mapping({}),
        deps=queue_flow_mod.QueueRenderDeps(
            load_plan_fn=lambda: plan,
            build_work_queue_fn=queue_flow_mod.build_backlog_queue,
            write_query_fn=lambda payload: written.append(payload),
        ),
    )

    out = capsys.readouterr().out
    assert written[0]["items"] == []
    assert "No items match scope 'missing'." in out
    assert "The full backlog still has 1 item;" in out
    assert "amussis backlog" in out
    assert "Nothing to do!" not in out


def test_build_and_render_backlog_queue_empty_does_not_claim_nothing_to_do(
    capsys,
) -> None:
    """An empty backlog is not an empty execution queue."""
    planned = _issue(
        "unused::src/a.py::planned",
        detector="unused",
        summary="Planned issue",
    )
    plan = empty_plan()
    plan["queue_order"] = [planned["id"]]

    written: list[dict] = []
    queue_flow_mod.build_and_render_backlog_queue(
        _args(),
        state={
            "issues": {planned["id"]: planned},
            "dimension_scores": {},
            "scan_path": ".",
            "potentials": {},
            "scan_count": 0,
        },
        config=ConfigView.from_mapping({}),
        deps=queue_flow_mod.QueueRenderDeps(
            resolve_lang_fn=lambda _args: SimpleNamespace(name="python"),
            load_plan_fn=lambda: plan,
            build_work_queue_fn=queue_flow_mod.build_backlog_queue,
            write_query_fn=lambda payload: written.append(payload),
        ),
    )

    out = capsys.readouterr().out
    assert written[0]["items"] == []
    assert "Backlog: 0 items" in out
    assert "No backlog items." in out
    assert "Nothing to do!" not in out
    assert "Queue cleared!" not in out


def test_build_and_render_empty_execution_queue_with_open_blocker_warns(capsys) -> None:
    """An empty queue with an open blocker must not claim there is nothing to do."""
    blocker = _issue(
        "security::src/a.py::hardcoded-token",
        detector="security",
        summary="Hard-coded credential",
    )
    blocker["tier"] = 4
    written: list[dict] = []

    queue_flow_mod.build_and_render_execution_queue(
        _args(),
        state={
            "issues": {blocker["id"]: blocker},
            "dimension_scores": {},
            "scan_path": ".",
            "potentials": {},
            "scan_count": 1,
            "last_scan": "2026-05-01T00:00:00+00:00",
            "strict_score": 95.0,
            "overall_score": 95.0,
            "objective_score": 95.0,
        },
        config=ConfigView.from_mapping({"target_strict_score": 90}),
        deps=queue_flow_mod.QueueRenderDeps(
            resolve_lang_fn=lambda _args: SimpleNamespace(name="python"),
            load_plan_fn=empty_plan,
            build_work_queue_fn=lambda *_a, **_k: {"items": [], "total": 0},
            write_query_fn=lambda payload: written.append(payload),
        ),
    )

    out = capsys.readouterr().out
    assert written[0]["items"] == []
    assert "Nothing to do!" not in out
    assert "Queue cleared!" not in out
    assert "1 open blocker remains" in out
    assert "meets target 90.0, but 1 open blocker remains" in out
    assert "before the target is met" not in out
    assert "Strict score: 95/100" in out


def test_build_and_render_backlog_queue_hides_execution_prompt(capsys) -> None:
    written: list[dict] = []
    item = {
        "id": "smells::b.py::y",
        "detector": "smells",
        "file": "b.py",
        "summary": "Backlog item",
        "primary_command": 'amussis plan resolve "smells::b.py::y" --note "fixed" --confirm',
    }

    queue_flow_mod.build_and_render_backlog_queue(
        _args(),
        state={
            "issues": {"y": {"status": "open"}},
            "dimension_scores": {},
            "scan_path": ".",
            "potentials": {},
            "scan_count": 0,
        },
        config=ConfigView.from_mapping({}),
        deps=queue_flow_mod.QueueRenderDeps(
            resolve_lang_fn=lambda _args: SimpleNamespace(name="python"),
            load_plan_fn=lambda: {"queue_order": ["smells::planned"]},
            build_work_queue_fn=lambda _state, *, options: {
                "items": [item],
                "total": 1,
            },
            write_query_fn=lambda payload: written.append(payload),
        ),
    )

    out = capsys.readouterr().out
    assert "Backlog item" in out
    assert "Start working on the task above." not in out
    assert "Backlog: 1 item" in out
    assert "Queue:" not in out
    assert written[0]["command"] == "backlog"
    assert written[0]["queue"]["mode"] == "backlog"
    assert "plan" not in written[0]


def test_build_and_render_queue_respects_explicit_view_flags(capsys) -> None:
    written: list[dict] = []
    item = {
        "id": "smells::b.py::y",
        "detector": "smells",
        "file": "b.py",
        "summary": "Custom backlog item",
        "primary_command": 'amussis plan resolve "smells::b.py::y" --note "fixed" --confirm',
    }

    queue_flow_mod.build_and_render_queue(
        _args(),
        state={
            "issues": {"y": {"status": "open"}},
            "dimension_scores": {},
            "scan_path": ".",
            "potentials": {},
            "scan_count": 0,
        },
        config=ConfigView.from_mapping({}),
        view=queue_flow_mod.QueueViewConfig(
            command_name="custom-backlog",
            show_plan_context=False,
            collapse_plan_clusters=False,
            show_execution_prompt=False,
        ),
        deps=queue_flow_mod.QueueRenderDeps(
            resolve_lang_fn=lambda _args: SimpleNamespace(name="python"),
            load_plan_fn=lambda: {"queue_order": ["smells::planned"]},
            build_work_queue_fn=lambda _state, *, options: {
                "items": [item],
                "total": 1,
            },
            write_query_fn=lambda payload: written.append(payload),
        ),
    )

    out = capsys.readouterr().out
    assert "Custom backlog item" in out
    assert "Start working on the task above." not in out
    assert written[0]["command"] == "custom-backlog"
    assert "plan" not in written[0]


def test_scoped_view_filters_postflight_scan_but_global_queue_keeps_it(capsys) -> None:
    plan = empty_plan()
    plan["refresh_state"]["lifecycle_phase"] = "execute"
    state = {
        "issues": {},
        "work_items": {},
        "dimension_scores": {},
        "scan_path": ".",
        "scan_count": 5,
        "subjective_assessments": {},
        "assessment_import_audit": [],
    }

    global_queue = build_execution_queue(
        state,
        options=QueueBuildOptions(
            count=None,
            plan=plan,
            include_subjective=True,
        ),
    )
    assert [item["id"] for item in global_queue["items"]] == [WORKFLOW_RUN_SCAN_ID]

    written: list[dict] = []
    queue_flow_mod.build_and_render_execution_queue(
        _args(scope="missing"),
        state=state,
        config=ConfigView.from_mapping({}),
        deps=queue_flow_mod.QueueRenderDeps(
            load_plan_fn=lambda: plan,
            write_query_fn=lambda payload: written.append(payload),
        ),
    )

    out = capsys.readouterr().out
    assert written[0]["items"] == []
    assert "No items match scope 'missing'." in out
    assert "The full queue still has 1 item" in out
    assert "Queue cleared!" not in out


def _render_idle_queue(state_strict: float, capsys) -> str:
    plan = empty_plan()
    plan["plan_start_scores"] = {"strict": 75.0}
    plan["refresh_state"]["postflight_scan_completed_at_scan_count"] = 5

    queue_flow_mod.build_and_render_execution_queue(
        _args(),
        state={
            "issues": {},
            "dimension_scores": {},
            "scan_path": ".",
            "potentials": {},
            "scan_count": 5,
            "scan_metadata": {"source": "scan"},
            "last_scan": "2026-12-01T00:00:00+00:00",
            "strict_score": state_strict,
        },
        config=ConfigView.from_mapping({}),
        deps=queue_flow_mod.QueueRenderDeps(
            load_plan_fn=lambda: plan,
            write_query_fn=lambda payload: None,
        ),
    )
    return capsys.readouterr().out


def test_idle_phase_line_does_not_imperatively_ask_for_a_scan(capsys) -> None:
    """Kills: a phase line still telling an idle agent to run a scan."""
    from amussis.app.commands.next.render_support import render_phase_context_line
    from amussis.engine._work_queue.snapshot import build_queue_snapshot
    from amussis.state_io import empty_state

    plan = empty_plan()
    snapshot = build_queue_snapshot(empty_state(), plan=plan)

    render_phase_context_line(snapshot, plan)

    out = capsys.readouterr().out
    assert "Phase:" in out
    assert "Cycle complete" in out
    assert "Run `amussis scan`" not in out


def test_cleared_queue_with_no_score_delta_does_not_ask_for_another_scan(capsys) -> None:
    """Kills: an idle queue alternating between 'Queue cleared!' and 'Nothing to do!'."""
    out = _render_idle_queue(75.0, capsys)

    assert "Queue cleared!" not in out
    assert "Run `amussis scan` now" not in out
    assert "Nothing to do!" in out


def test_cleared_queue_with_a_score_delta_asks_for_a_final_scan(capsys) -> None:
    out = _render_idle_queue(82.0, capsys)

    assert "Queue cleared!" in out
    assert "Run `amussis scan` now" in out
    assert "Nothing to do!" not in out


@pytest.mark.parametrize(
    ("case", "args_overrides", "issue_statuses", "cluster"),
    [
        ("scope", {"scope": "missing"}, ("open",), None),
        ("cluster", {}, ("fixed", "open"), "auth"),
        ("status", {"scope": "missing", "status": "fixed"}, ("open",), None),
        ("status_only", {"status": "fixed"}, ("open",), None),
    ],
    ids=["scope", "cluster", "status", "status_only"],
)
def test_empty_execution_view_respects_filter_context(
    case,
    args_overrides,
    issue_statuses,
    cluster,
    capsys,
) -> None:
    issues = [
        dict(
            _issue(
                f"smells::src/{chr(97 + index)}.py::issue",
                file=f"src/{chr(97 + index)}.py",
            ),
            status=status,
        )
        for index, status in enumerate(issue_statuses)
    ]
    plan = empty_plan()
    plan["plan_start_scores"] = {"strict": 75.0}
    plan["queue_order"] = [issue["id"] for issue in issues]
    plan["refresh_state"]["postflight_scan_completed_at_scan_count"] = 5
    if cluster:
        plan["clusters"] = {cluster: {"issue_ids": [issues[0]["id"]]}}
        plan["active_cluster"] = cluster

    written: list[dict] = []
    queue_flow_mod.build_and_render_execution_queue(
        _args(**args_overrides),
        state={
            "issues": {issue["id"]: issue for issue in issues},
            "dimension_scores": {},
            "scan_path": ".",
            "potentials": {},
            "scan_count": 5,
        },
        config=ConfigView.from_mapping({}),
        deps=queue_flow_mod.QueueRenderDeps(
            load_plan_fn=lambda: plan,
            write_query_fn=lambda payload: written.append(payload),
        ),
    )

    out = capsys.readouterr().out
    assert written[0]["items"] == []
    assert "Queue cleared!" not in out
    assert "Run `amussis scan` now" not in out
    if case == "status":
        assert "No items match scope 'missing' with status 'fixed'." in out
        assert "full queue still has" not in out
    elif case == "status_only":
        assert "No items match status 'fixed'." in out
        assert "full queue still has" not in out
    else:
        filter_name = "scope 'missing'" if case == "scope" else "cluster 'auth'"
        assert f"No items match {filter_name}." in out
        assert "The full queue still has 1 item" in out
        if case == "cluster":
            assert "amussis plan focus --clear" in out


def _dependency_plan(issues: list[dict], clusters: dict) -> dict:
    plan = empty_plan()
    plan["queue_order"] = [issue["id"] for issue in issues]
    plan["plan_start_scores"] = {"strict": 75.0}
    plan["refresh_state"]["postflight_scan_completed_at_scan_count"] = 5
    plan["clusters"] = clusters
    return plan


def _run_dependency_view(
    issues: list[dict], plan: dict, capsys, **args_overrides
) -> tuple[dict, str]:
    issue_map = {issue["id"]: issue for issue in issues}
    state = {
        "issues": issue_map,
        "work_items": issue_map,
        "dimension_scores": {},
        "scan_path": ".",
        "potentials": {},
        "scan_count": 5,
    }
    state_before = json.loads(json.dumps(state))
    plan_before = json.loads(json.dumps(plan))
    written: list[dict] = []

    queue_flow_mod.build_and_render_execution_queue(
        _args(count=20, explain=True, format="json", **args_overrides),
        state=state,
        config={},
        deps=queue_flow_mod.QueueRenderDeps(
            load_plan_fn=lambda: plan,
            write_query_fn=lambda payload: written.append(payload),
        ),
    )

    out = capsys.readouterr().out
    assert len(written) == 1
    assert state == state_before
    assert plan == plan_before
    assert json.loads(out) == written[0]
    return written[0], out


def test_next_json_and_explain_surface_dependency_metadata_without_warnings(
    capsys,
) -> None:
    issues = [
        _issue("smells::src/base.py::one", file="src/base.py"),
        _issue("smells::src/feature.py::one", file="src/feature.py"),
        _issue("smells::src/feature.py::two", file="src/feature.py"),
    ]
    plan = _dependency_plan(
        issues,
        {
            "foundation": {
                "issue_ids": [issues[0]["id"]],
                "depends_on_clusters": [],
                "dependency_order": 0,
                "priority": 0,
                "execution_status": "active",
            },
            "feature": {
                "issue_ids": [issue["id"] for issue in issues[1:]],
                "depends_on_clusters": ["foundation"],
                "dependency_order": 2,
                "priority": 1,
                "execution_status": "active",
            },
        },
    )

    payload, _out = _run_dependency_view(issues, plan, capsys)

    assert [item["id"] for item in payload["items"]] == [issues[0]["id"], "feature"]
    assert payload["queue"]["total"] == 2
    assert payload["queue"]["shown_total"] == 2
    feature = payload["items"][1]
    assert feature["depends_on_clusters"] == ["foundation"]
    assert feature["dependency_order"] == 2
    assert feature["priority"] == 1
    assert feature["execution_status"] == "active"
    assert "dependency_warnings" not in feature

    summaries = {cluster["name"]: cluster for cluster in payload["plan"]["clusters"]}
    assert summaries["foundation"]["depends_on_clusters"] == []
    assert summaries["foundation"]["dependency_order"] == 0
    assert summaries["foundation"]["priority"] == 0
    assert summaries["feature"]["depends_on_clusters"] == ["foundation"]
    assert summaries["feature"]["dependency_order"] == 2
    assert summaries["feature"]["priority"] == 1
    assert summaries["feature"]["execution_status"] == "active"
    assert all(
        "dependency_warnings" not in cluster for cluster in summaries.values()
    )

    explanation = payload["queue_explanation"]
    assert "feature: depends on foundation" in explanation
    assert "dependency_order=2" in explanation
    assert "priority=1" in explanation
    assert "execution_status=active" in explanation
    assert "queue order and resolve eligibility are unchanged" in explanation
    assert "File-edit independence is not proven" in explanation
    assert any(
        "informational only" in note and "resolve eligibility" in note
        for note in payload["agent_notes"]
    )


def test_next_json_and_explain_warn_about_dependency_anomalies(capsys) -> None:
    names = ["dangling", "self", "cycle-a", "cycle-b", "cycle-c"]
    issues = [
        _issue(f"smells::src/{name}.py::{suffix}", file=f"src/{name}.py")
        for name in names
        for suffix in ("one", "two")
    ]
    issue_ids = iter(issue["id"] for issue in issues)
    unknown_dependency = "missing\x1b[2J\nforged"
    dependencies = {
        "dangling": [unknown_dependency],
        "self": ["self"],
        "cycle-a": ["cycle-b"],
        "cycle-b": ["cycle-c"],
        "cycle-c": ["cycle-a"],
    }
    clusters = {
        name: {
            "issue_ids": [next(issue_ids), next(issue_ids)],
            "depends_on_clusters": dependencies[name],
            "execution_status": "active",
        }
        for name in names
    }
    plan = _dependency_plan(issues, clusters)

    payload, _out = _run_dependency_view(issues, plan, capsys)

    assert [item["id"] for item in payload["items"]] == names
    assert payload["queue"]["total"] == len(names)
    by_name = {item["id"]: item for item in payload["items"]}
    dangling_warning = by_name["dangling"]["dependency_warnings"][0]
    assert "unknown cluster" in dangling_warning
    assert unknown_dependency in dangling_warning
    assert by_name["dangling"]["depends_on_clusters"] == [unknown_dependency]
    assert "depends on itself" in by_name["self"]["dependency_warnings"][0]

    cycle = "cycle-a -> cycle-b -> cycle-c -> cycle-a"
    for name in ("cycle-a", "cycle-b", "cycle-c"):
        assert any(cycle in warning for warning in by_name[name]["dependency_warnings"])

    explanation = payload["queue_explanation"]
    assert "unknown cluster" in explanation
    assert "depends on itself" in explanation
    assert cycle in explanation
    assert "\x1b" not in explanation
    assert "\nforged" not in explanation
    assert "forged" in explanation


def test_dependency_warnings_cover_every_scc_member_with_valid_witness() -> None:
    dependencies = {
        "a": ["b", "c"],
        "b": ["a"],
        "c": ["b"],
        "x": ["y"],
        "y": ["x"],
        "top": ["left", "right"],
        "left": ["shared"],
        "right": ["shared"],
        "shared": [],
    }
    plan = {
        "clusters": {
            name: {"depends_on_clusters": declared}
            for name, declared in dependencies.items()
        }
    }

    warnings = cluster_dependency_warnings(plan)

    assert set(warnings) == {"a", "b", "c", "x", "y"}
    for component in ({"a", "b", "c"}, {"x", "y"}):
        component_warnings = [warnings[name] for name in component]
        assert all(len(member_warnings) == 1 for member_warnings in component_warnings)
        assert len({member_warnings[0] for member_warnings in component_warnings}) == 1

        warning = component_warnings[0][0]
        prefix = "Dependency cycle: "
        assert warning.startswith(prefix) and warning.endswith(".")
        cycle = warning[len(prefix) : -1].split(" -> ")
        assert len(cycle) >= 3
        assert cycle[0] == cycle[-1]
        assert set(cycle[:-1]) <= component
        for source, target in zip(cycle, cycle[1:], strict=False):
            assert target in dependencies[source]


def test_next_json_and_explain_warn_every_multi_cycle_scc_member(capsys) -> None:
    names = ["a", "b", "c"]
    issues = [
        _issue(f"smells::src/{name}.py::{suffix}", file=f"src/{name}.py")
        for name in names
        for suffix in ("one", "two")
    ]
    issue_ids = iter(issue["id"] for issue in issues)
    dependencies = {"a": ["b", "c"], "b": ["a"], "c": ["b"]}
    clusters = {
        name: {
            "issue_ids": [next(issue_ids), next(issue_ids)],
            "depends_on_clusters": dependencies[name],
            "execution_status": "active",
        }
        for name in names
    }
    plan = _dependency_plan(issues, clusters)

    payload, _out = _run_dependency_view(issues, plan, capsys)

    by_name = {item["id"]: item for item in payload["items"]}
    summaries = {cluster["name"]: cluster for cluster in payload["plan"]["clusters"]}
    item_cycle_membership = {
        name: any(
            warning.startswith("Dependency cycle: ")
            for warning in by_name[name].get("dependency_warnings", [])
        )
        for name in names
    }
    summary_cycle_membership = {
        name: any(
            warning.startswith("Dependency cycle: ")
            for warning in summaries[name].get("dependency_warnings", [])
        )
        for name in names
    }
    explanation_lines = payload["queue_explanation"].splitlines()
    c_explanation_warning = any(
        line.startswith("      c: depends on b")
        and index + 1 < len(explanation_lines)
        and explanation_lines[index + 1].startswith(
            "      WARNING: Dependency cycle: "
        )
        for index, line in enumerate(explanation_lines)
    )

    assert item_cycle_membership == dict.fromkeys(names, True)
    assert summary_cycle_membership == dict.fromkeys(names, True)
    assert c_explanation_warning


def test_next_json_and_explain_leave_shared_dependency_dag_silent(capsys) -> None:
    dependencies = {
        "top": ["left", "right"],
        "left": ["shared"],
        "right": ["shared"],
        "shared": [],
    }
    issues = [
        _issue(f"smells::src/{name}.py::{suffix}", file=f"src/{name}.py")
        for name in dependencies
        for suffix in ("one", "two")
    ]
    issue_ids = iter(issue["id"] for issue in issues)
    clusters = {
        name: {
            "issue_ids": [next(issue_ids), next(issue_ids)],
            "depends_on_clusters": declared,
            "execution_status": "active",
        }
        for name, declared in dependencies.items()
    }
    plan = _dependency_plan(issues, clusters)

    payload, _out = _run_dependency_view(issues, plan, capsys)

    assert all("dependency_warnings" not in item for item in payload["items"])
    assert all(
        "dependency_warnings" not in cluster
        for cluster in payload["plan"]["clusters"]
    )
    assert "Dependency cycle: " not in payload["queue_explanation"]


def _focused_cycle_plan() -> tuple[list[dict], dict]:
    names = ["focused", "cycle-a", "cycle-b"]
    issues = [
        _issue(f"smells::src/{name}.py::{suffix}", file=f"src/{name}.py")
        for name in names
        for suffix in ("one", "two")
    ]
    issue_ids = iter(issue["id"] for issue in issues)
    clusters = {
        "focused": {
            "issue_ids": [next(issue_ids), next(issue_ids)],
            "depends_on_clusters": [],
            "execution_status": "active",
        },
        "cycle-a": {
            "issue_ids": [next(issue_ids), next(issue_ids)],
            "depends_on_clusters": ["cycle-b"],
            "execution_status": "active",
        },
        "cycle-b": {
            "issue_ids": [next(issue_ids), next(issue_ids)],
            "depends_on_clusters": ["cycle-a"],
            "execution_status": "active",
        },
    }
    return issues, _dependency_plan(issues, clusters)


def test_focused_cluster_explain_hides_unrelated_dependency_warnings(capsys) -> None:
    issues, plan = _focused_cycle_plan()

    payload, _out = _run_dependency_view(issues, plan, capsys, cluster="focused")

    assert [item["id"] for item in payload["items"]] == [
        issues[0]["id"],
        issues[1]["id"],
    ]
    explanation = payload["queue_explanation"]
    assert "focused: execution_status=active" in explanation
    assert "cycle-a" not in explanation
    assert "cycle-b" not in explanation
    assert "Dependency cycle" not in explanation
    summaries = {cluster["name"]: cluster for cluster in payload["plan"]["clusters"]}
    assert summaries["cycle-a"]["dependency_warnings"] == [
        "Dependency cycle: cycle-a -> cycle-b -> cycle-a."
    ]


def test_focused_cluster_explain_keeps_cycle_warning_for_requested_cluster(
    capsys,
) -> None:
    issues, plan = _focused_cycle_plan()

    payload, _out = _run_dependency_view(issues, plan, capsys, cluster="cycle-a")

    assert [item["id"] for item in payload["items"]] == [
        issues[2]["id"],
        issues[3]["id"],
    ]
    explanation = payload["queue_explanation"]
    assert explanation.count("Dependency cycle:") == 1
    assert "Dependency cycle: cycle-a -> cycle-b -> cycle-a." in explanation
    assert "focused:" not in explanation


def test_cluster_drilldown_json_items_carry_dependency_warnings(capsys) -> None:
    issues, plan = _focused_cycle_plan()

    payload, _out = _run_dependency_view(issues, plan, capsys, cluster="cycle-a")

    assert [item["id"] for item in payload["items"]] == [
        issues[2]["id"],
        issues[3]["id"],
    ]
    expected = ["Dependency cycle: cycle-a -> cycle-b -> cycle-a."]
    assert all(item.get("kind") != "cluster" for item in payload["items"])
    assert all(item["dependency_warnings"] == expected for item in payload["items"])


def test_build_query_payload_attaches_warnings_via_plan_cluster_name() -> None:
    from amussis.app.commands.next import output as next_output

    plan = {
        "clusters": {
            "cycle-a": {"issue_ids": ["smells::src/a.py::one"], "depends_on_clusters": ["cycle-b"]},
            "cycle-b": {"issue_ids": [], "depends_on_clusters": ["cycle-a"]},
        },
        "queue_order": ["smells::src/a.py::one"],
    }
    items = [
        {
            "id": "smells::src/a.py::one",
            "kind": "issue",
            "plan_cluster": {"name": "cycle-a"},
        }
    ]

    payload = next_output.build_query_payload(
        {"total": 1}, items, command="next", narrative=None, plan=plan
    )

    assert payload["items"][0]["dependency_warnings"] == [
        "Dependency cycle: cycle-a -> cycle-b -> cycle-a."
    ]


def test_next_json_omits_malformed_dependency_metadata(capsys) -> None:
    issues = [
        _issue(f"smells::src/{name}.py::{suffix}", file=f"src/{name}.py")
        for name in ("bad", "good")
        for suffix in ("one", "two")
    ]
    issue_ids = iter(issue["id"] for issue in issues)
    clusters = {
        "bad": {
            "issue_ids": [next(issue_ids), next(issue_ids)],
            "depends_on_clusters": [],
            "dependency_order": True,
            "priority": "high",
            "execution_status": 123,
        },
        "good": {
            "issue_ids": [next(issue_ids), next(issue_ids)],
            "depends_on_clusters": [],
            "dependency_order": 0,
            "priority": 0,
            "execution_status": "active",
        },
    }
    plan = _dependency_plan(issues, clusters)

    payload, _out = _run_dependency_view(issues, plan, capsys)

    by_id = {item["id"]: item for item in payload["items"]}
    assert "dependency_order" not in by_id["bad"]
    assert "priority" not in by_id["bad"]
    assert by_id["bad"]["execution_status"] == "review"
    assert by_id["good"]["dependency_order"] == 0
    assert by_id["good"]["priority"] == 0
    assert by_id["good"]["execution_status"] == "active"
    summaries = {cluster["name"]: cluster for cluster in payload["plan"]["clusters"]}
    for key in ("dependency_order", "priority", "execution_status"):
        assert key not in summaries["bad"]
    assert summaries["good"]["dependency_order"] == 0
    assert summaries["good"]["priority"] == 0
    assert summaries["good"]["execution_status"] == "active"
    explanation = payload["queue_explanation"]
    assert "dependency_order=True" not in explanation
    assert "priority=high" not in explanation
    assert "execution_status=123" not in explanation
    assert "dependency_order=0" in explanation


def test_dependency_warnings_deduplicate_duplicate_declarations() -> None:
    plan = {
        "clusters": {
            "self": {"depends_on_clusters": ["self", "self"]},
            "dangling": {"depends_on_clusters": ["missing", "missing"]},
            "a": {"depends_on_clusters": ["b", "b"]},
            "b": {"depends_on_clusters": ["a", "a"]},
        }
    }

    warnings = cluster_dependency_warnings(plan)

    assert warnings["self"] == ['Cluster "self" depends on itself.']
    assert warnings["dangling"] == [
        'Cluster "dangling" depends on unknown cluster "missing".'
    ]
    assert warnings["a"] == ["Dependency cycle: a -> b -> a."]
    assert warnings["b"] == ["Dependency cycle: a -> b -> a."]


def test_next_json_deduplicates_duplicate_declared_dependencies(capsys) -> None:
    issues = [
        _issue("smells::src/dup.py::one", file="src/dup.py"),
        _issue("smells::src/dup.py::two", file="src/dup.py"),
    ]
    plan = _dependency_plan(
        issues,
        {
            "dup": {
                "issue_ids": [issue["id"] for issue in issues],
                "depends_on_clusters": ["missing", "missing", "dup", "dup"],
                "execution_status": "active",
            }
        },
    )

    payload, _out = _run_dependency_view(issues, plan, capsys)

    item = payload["items"][0]
    expected_warnings = [
        'Cluster "dup" depends on unknown cluster "missing".',
        'Cluster "dup" depends on itself.',
    ]
    assert item["depends_on_clusters"] == ["missing", "dup"]
    assert item["dependency_warnings"] == expected_warnings
    summary = payload["plan"]["clusters"][0]
    assert summary["depends_on_clusters"] == ["missing", "dup"]
    assert summary["dependency_warnings"] == expected_warnings
    explanation = payload["queue_explanation"]
    assert explanation.count(expected_warnings[0]) == 1
    assert explanation.count(expected_warnings[1]) == 1
    assert "dup: depends on missing, dup;" in explanation


def test_serialize_item_cleans_nested_plan_cluster_dependency_metadata() -> None:
    from amussis.app.commands.next import output as next_output

    malformed = next_output.serialize_item(
        {
            "id": "smells::src/a.py::one",
            "kind": "issue",
            "plan_cluster": {
                "name": "cycle-a",
                "description": "cycle cluster",
                "total_items": 2,
                "action_steps": [{"step": 1}],
                "depends_on_clusters": ["cycle-b", 123, "cycle-b", True, ["x"], {"y": 1}, None, ""],
                "dependency_order": True,
                "priority": "high",
                "execution_status": 123,
            },
        }
    )
    assert malformed["plan_cluster"] == {
        "name": "cycle-a",
        "description": "cycle cluster",
        "total_items": 2,
        "action_steps": [{"step": 1}],
        "depends_on_clusters": ["cycle-b", ""],
    }

    valid = next_output.serialize_item(
        {
            "id": "smells::src/a.py::one",
            "kind": "issue",
            "plan_cluster": {
                "name": "good",
                "depends_on_clusters": ["base"],
                "dependency_order": 0,
                "priority": 0,
                "execution_status": "active",
            },
        }
    )
    assert valid["plan_cluster"]["dependency_order"] == 0
    assert valid["plan_cluster"]["priority"] == 0
    assert valid["plan_cluster"]["execution_status"] == "active"
    assert valid["plan_cluster"]["depends_on_clusters"] == ["base"]


def _divergent_stamp_cycle_plan() -> tuple[list[dict], dict]:
    """Canonical manual `clean` stamp + `auto` cycle-a membership."""
    issues = [
        _issue("smells::src/div.py::one", file="src/div.py"),
        _issue("smells::src/sib.py::one", file="src/sib.py"),
    ]
    clusters = {
        "clean": {
            "issue_ids": [issues[0]["id"]],
            "depends_on_clusters": [],
            "execution_status": "active",
            "auto": False,
        },
        "cycle-a": {
            "issue_ids": [issue["id"] for issue in issues],
            "depends_on_clusters": ["cycle-b"],
            "execution_status": "active",
            "auto": True,
        },
        "cycle-b": {
            "issue_ids": [],
            "depends_on_clusters": ["cycle-a"],
            "execution_status": "active",
            "auto": True,
        },
    }
    plan = _dependency_plan(issues, clusters)
    plan["overrides"] = {issues[0]["id"]: {"cluster": "clean"}}
    return issues, plan


def test_cluster_drilldown_divergent_stamp_falls_back_to_membership_warnings(
    capsys,
) -> None:
    issues, plan = _divergent_stamp_cycle_plan()

    payload, _out = _run_dependency_view(issues, plan, capsys, cluster="cycle-a")

    assert [item["id"] for item in payload["items"]] == [
        issues[0]["id"],
        issues[1]["id"],
    ]
    by_id = {item["id"]: item for item in payload["items"]}
    # Override stamp is preserved; it just carries no warning itself.
    assert by_id[issues[0]["id"]]["plan_cluster"]["name"] == "clean"
    expected = ["Dependency cycle: cycle-a -> cycle-b -> cycle-a."]
    assert all(item["dependency_warnings"] == expected for item in payload["items"])
    summaries = {cluster["name"]: cluster for cluster in payload["plan"]["clusters"]}
    assert summaries["cycle-a"]["dependency_warnings"] == expected
    assert expected[0] in payload["queue_explanation"]


def test_divergent_stamp_membership_warning_attaches_without_drilldown(
    capsys,
) -> None:
    # build_query_payload has no drill-down context: membership warnings attach
    # to issue items in every view, exactly as membership-only items already did.
    issues, plan = _divergent_stamp_cycle_plan()

    payload, _out = _run_dependency_view(issues, plan, capsys)

    by_id = {item["id"]: item for item in payload["items"] if item.get("kind") != "cluster"}
    expected = ["Dependency cycle: cycle-a -> cycle-b -> cycle-a."]
    assert by_id[issues[0]["id"]]["dependency_warnings"] == expected
    assert by_id[issues[1]["id"]]["dependency_warnings"] == expected


def test_build_query_payload_divergent_and_malformed_stamps_use_membership() -> None:
    from amussis.app.commands.next import output as next_output

    cycle_warning = "Dependency cycle: cycle-a -> cycle-b -> cycle-a."
    plan = {
        "clusters": {
            "clean": {"issue_ids": ["div", "clean-only"], "depends_on_clusters": []},
            "cycle-a": {
                "issue_ids": ["div", "malformed", "empty", "stamped-warned"],
                "depends_on_clusters": ["cycle-b"],
            },
            "cycle-b": {"issue_ids": [], "depends_on_clusters": ["cycle-a"]},
            "selfy": {"issue_ids": [], "depends_on_clusters": ["selfy"]},
        },
        "queue_order": ["div", "malformed", "empty", "stamped-warned", "clean-only"],
    }
    items = [
        {
            "id": "div",
            "kind": "issue",
            "plan_cluster": {"name": "clean"},
        },
        {
            "id": "malformed",
            "kind": "issue",
            "plan_cluster": {"name": 123},
        },
        {
            "id": "empty",
            "kind": "issue",
            "plan_cluster": {"name": ""},
        },
        {
            "id": "stamped-warned",
            "kind": "issue",
            "plan_cluster": {"name": "selfy"},
        },
        {
            "id": "clean-only",
            "kind": "issue",
            "plan_cluster": {"name": "clean"},
        },
    ]

    payload = next_output.build_query_payload(
        {"total": len(items)}, items, command="next", narrative=None, plan=plan
    )

    by_id = {item["id"]: item for item in payload["items"]}
    assert by_id["div"]["dependency_warnings"] == [cycle_warning]
    assert by_id["malformed"]["dependency_warnings"] == [cycle_warning]
    assert by_id["empty"]["dependency_warnings"] == [cycle_warning]
    # A stamped cluster that itself has warnings still wins over membership.
    assert by_id["stamped-warned"]["dependency_warnings"] == [
        'Cluster "selfy" depends on itself.'
    ]
    # Stamped clean with no warned membership stays warning-free.
    assert "dependency_warnings" not in by_id["clean-only"]


def test_next_json_keeps_only_string_declared_dependencies(capsys) -> None:
    issues = [
        _issue("smells::src/da.py::one", file="src/da.py"),
        _issue("smells::src/da.py::two", file="src/da.py"),
    ]
    mixed: list = ["db", 123, True, 1.5, ["x"], {"y": 1}, "db", None, ""]
    plan = _dependency_plan(
        issues,
        {
            "da": {
                "issue_ids": [issue["id"] for issue in issues],
                "depends_on_clusters": mixed,
                "execution_status": "active",
            },
            "db": {"issue_ids": [], "depends_on_clusters": []},
        },
    )

    payload, _out = _run_dependency_view(issues, plan, capsys)

    by_id = {item["id"]: item for item in payload["items"]}
    # Strings only (empty string kept, matching the warnings path), deduped.
    assert by_id["da"]["depends_on_clusters"] == ["db", ""]
    summaries = {cluster["name"]: cluster for cluster in payload["plan"]["clusters"]}
    assert summaries["da"]["depends_on_clusters"] == ["db", ""]
    assert by_id["da"]["dependency_warnings"] == [
        'Cluster "da" depends on unknown cluster "".'
    ]
    explanation = payload["queue_explanation"]
    assert "da: depends on db" in explanation
    for leaked in ("123", "True", "1.5", "['x']", "{'y': 1}", "None"):
        assert leaked not in explanation
    # _run_dependency_view asserts the persisted plan is unchanged.
    assert plan["clusters"]["da"]["depends_on_clusters"] == mixed
