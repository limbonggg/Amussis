"""Direct coverage tests for next-command helper modules."""

from __future__ import annotations

import argparse

import pytest

import amussis.app.commands.helpers.queue_progress_render as queue_render_mod
import amussis.tests.commands._next_queue_helpers as next_queue_helpers
import amussis.app.commands.next.flow_helpers as flow_helpers_mod
import amussis.app.commands.next.options as options_mod
import amussis.app.commands.next.render_support as support_mod
import amussis.app.commands.next.render_workflow as workflow_render_mod
from amussis.base.exception_sets import EXIT_USAGE, UsageError


@pytest.mark.parametrize(
    ("issue_id", "expected_file"),
    [
        ("smells::src/foo.py::name", "src/foo.py"),
        ("smells::foo.py::name", "src/foo.py"),
        ("review", "src/review.py"),
    ],
)
def test_make_issue_normalizes_the_file_path(
    issue_id: str, expected_file: str
) -> None:
    issue = next_queue_helpers.make_issue(issue_id)
    assert issue["id"] == issue_id
    assert issue["file"] == expected_file


def test_next_options_from_args_defaults_and_overrides() -> None:
    defaults = options_mod.NextOptions.from_args(argparse.Namespace())
    assert defaults.count == 1
    assert defaults.status == "open"
    assert defaults.output_format == "terminal"

    args = argparse.Namespace(
        count=5,
        scope="src/",
        status="all",
        group="detector",
        explain=True,
        cluster="auto/test",
        include_skipped=True,
        output="out.txt",
        format="json",
    )
    parsed = options_mod.NextOptions.from_args(args)
    assert parsed.count == 5
    assert parsed.scope == "src/"
    assert parsed.output_file == "out.txt"
    assert parsed.output_format == "json"


@pytest.mark.parametrize("raw", [0, -1, -5, "0", "-3"])
def test_next_options_rejects_a_non_positive_count(raw) -> None:
    """``--count`` is a page size, so zero and negatives are refused as bad input.

    The old ``int(raw or 1)`` coerced every falsy value to 1 and passed negatives
    through to ``visible[:-5]``, which silently drops the *tail* of the queue and
    prints a shorter page as if it were the requested one. A caller that asked for
    5 items and got 2 has no way to notice. ``backlog --count`` already refuses
    this at the parser with the shared ``positive_int`` type; ``next`` has no such
    parser hook, so the validation lives where the option is built.
    """
    with pytest.raises(UsageError) as excinfo:
        options_mod.NextOptions.from_args(argparse.Namespace(count=raw))
    assert excinfo.value.exit_code == EXIT_USAGE
    assert "--count must be at least 1" in excinfo.value.message


def test_next_options_accepts_string_counts_and_omission() -> None:
    """A positive count still parses, however the shell delivered it."""
    assert options_mod.NextOptions.from_args(argparse.Namespace()).count == 1
    for raw in (1, "1", 12, "12"):
        assert options_mod.NextOptions.from_args(argparse.Namespace(count=raw)).count == int(raw)


def test_flow_helpers_focus_context_and_safe_merge(monkeypatch) -> None:
    plan = {
        "active_cluster": "auto/test",
        "clusters": {
            "auto/test": {"issue_ids": ["a"]},
            "manual": {"issue_ids": ["b"]},
        },
    }
    assert flow_helpers_mod.resolve_cluster_focus(plan, cluster_arg=None, scope=None) == "auto/test"
    assert flow_helpers_mod.resolve_cluster_focus(plan, cluster_arg="manual", scope=None) == "manual"

    stale = {"active_cluster": "ghost", "clusters": {"auto/test": {"issue_ids": ["a"]}}}
    assert flow_helpers_mod.resolve_cluster_focus(stale, cluster_arg=None, scope=None) is None

    with pytest.raises(UsageError, match="typo"):
        flow_helpers_mod.resolve_cluster_focus(plan, cluster_arg="typo", scope=None)

    monkeypatch.setattr(flow_helpers_mod, "get_plan_start_strict", lambda _plan: 88.1)
    monkeypatch.setattr(flow_helpers_mod, "plan_aware_queue_breakdown", lambda *_a, **_k: {"ok": True})
    strict, breakdown = flow_helpers_mod.plan_queue_context(state={}, plan_data=plan, context=None)
    assert strict == 88.1
    assert breakdown == {"ok": True}

    monkeypatch.setattr(flow_helpers_mod, "merge_potentials", lambda _raw: (_ for _ in ()).throw(TypeError("bad")))
    raw = {"a": 1}
    assert flow_helpers_mod.merge_potentials_safe(raw) == raw


def test_queue_progress_render_helpers() -> None:
    from amussis.app.commands.helpers.queue_progress import QueueBreakdown

    breakdown = QueueBreakdown(
        queue_total=3,
        workflow=1,
        plan_ordered=2,
        skipped=1,
        subjective=0,
    )
    assert queue_render_mod.format_plan_delta(80.0, 79.0) == "+1.0"
    assert queue_render_mod.format_plan_delta(80.0, 80.02) == ""
    headline = queue_render_mod.format_queue_headline(breakdown)
    assert headline.startswith("Queue: 3")
    assert "1 planning step" in headline
    assert "2 planned" in headline
    assert "1 skipped" in headline
    block = queue_render_mod.format_queue_block(breakdown, frozen_score=79.0, live_score=80.0)
    assert any("strict 80/100" in line and "+1.0" in line for line, _tone in block)



def test_cluster_action_commands_are_parseable_semantic_fields() -> None:
    commands = support_mod.cluster_action_commands("manual/refactor-a")
    assert sorted(commands) == ["drill_in", "focus", "resolve_all", "skip"]
    assert commands["drill_in"] == "amussis next --cluster manual/refactor-a --count 10"
    assert commands["focus"] == "amussis plan focus manual/refactor-a"
    assert commands["skip"] == "amussis plan skip manual/refactor-a"
    assert (
        commands["resolve_all"]
        == 'amussis plan resolve manual/refactor-a --note "<what you did>" --confirm'
    )


def test_workflow_render_helpers(capsys) -> None:
    assert workflow_render_mod.step_text("x") == "x"
    assert workflow_render_mod.step_text({"title": "Do thing"}) == "Do thing"

    workflow_render_mod.render_workflow_action(
        {"summary": "Create plan", "primary_command": "amussis plan triage"},
        colorize_fn=lambda text, _tone=None: text,
    )
    stage_item = {
        "summary": "Triage: Reflect",
        "detail": {"total_review_issues": 5},
        "is_blocked": True,
        "blocked_by": ["triage::observe"],
    }
    workflow_render_mod.render_workflow_stage(
        stage_item,
        colorize_fn=lambda text, _tone=None: text,
        workflow_stage_name_fn=lambda _item: "reflect",
    )
    out = capsys.readouterr().out
    assert "Planning step" in out
    assert "Blocked by: observe" in out


def test_workflow_render_action_shows_decision_options(capsys) -> None:
    workflow_render_mod.render_workflow_action(
        {
            "summary": "Deferred backlog",
            "detail": {
                "planning_tools": [
                    {
                        "label": "Review deferred backlog",
                        "command": "amussis plan queue --include-skipped",
                    },
                ],
                "decision_options": [
                    {"label": "Reactivate", "command": 'amussis plan unskip "*"'},
                    {"label": "Wontfix", "command": 'amussis plan skip --permanent "*"'},
                ]
            },
            "primary_command": 'amussis plan unskip "*"',
        },
        colorize_fn=lambda text, _tone=None: text,
    )
    out = capsys.readouterr().out
    assert "Planning tools" in out
    assert "plan queue --include-skipped" in out
    assert "Decision options" in out
    assert "Reactivate" in out
    assert "Wontfix" in out
