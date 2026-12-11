"""Regression tests for triage guardrails around deferred mid-cycle triage."""

from __future__ import annotations

import io

import pytest

from amussis.app.commands.helpers.guardrails import (
    print_triage_guardrail_info,
    print_triage_state_line,
    require_triage_current_or_exit,
    triage_guardrail_messages,
    triage_guardrail_status,
    triage_state_line,
)
from amussis.base.exception_sets import CommandError
from amussis.engine._plan.schema import empty_plan


def _pending_triage_plan() -> dict:
    plan = empty_plan()
    plan["plan_start_scores"] = {"strict": 72.0}
    plan["epic_triage_meta"] = {"triaged_ids": ["review::old"]}
    return plan


def _pending_triage_state() -> dict:
    return {
        "issues": {
            "obj::1": {
                "id": "obj::1",
                "status": "open",
                "detector": "complexity",
                "summary": "Objective work still open",
            },
            "review::old": {
                "id": "review::old",
                "status": "open",
                "detector": "review",
                "summary": "Previously triaged review issue",
                "detail": {"dimension": "naming"},
            },
            "review::new": {
                "id": "review::new",
                "status": "open",
                "detector": "review",
                "summary": "New review issue",
                "detail": {"dimension": "naming"},
            },
        }
    }


def test_triage_guardrail_status_marks_pending_behind_objective_backlog() -> None:
    result = triage_guardrail_status(
        plan=_pending_triage_plan(),
        state=_pending_triage_state(),
    )

    assert result.is_stale is True
    assert result.pending_behind_objective_backlog is True
    assert result.new_ids == {"review::new"}


def test_triage_guardrail_messages_use_pending_copy_when_triage_is_deferred() -> None:
    messages = triage_guardrail_messages(
        plan=_pending_triage_plan(),
        state=_pending_triage_state(),
    )

    assert any("activate after the current objective backlog is clear" in msg for msg in messages)
    assert any(msg.startswith("TRIAGE PENDING") for msg in messages)
    assert not any("Run the staged triage runner" in msg for msg in messages)


def test_require_triage_current_allows_objective_resolve_while_pending(capsys) -> None:
    require_triage_current_or_exit(
        state=_pending_triage_state(),
        plan=_pending_triage_plan(),
        patterns=["obj::1"],
        attest="",
    )

    out = capsys.readouterr().out
    assert "TRIAGE PENDING" in out


def test_require_triage_current_blocks_review_resolve_while_pending() -> None:
    with pytest.raises(CommandError) as exc_info:
        require_triage_current_or_exit(
            state=_pending_triage_state(),
            plan=_pending_triage_plan(),
            patterns=["review::new"],
            attest="",
        )

    assert "triage is pending behind the current objective backlog" in str(exc_info.value)
    assert exc_info.value.exit_code == 3


def _first_cycle_plan() -> dict:
    plan = empty_plan()
    plan["epic_triage_meta"] = {}
    return plan


def _first_cycle_state() -> dict:
    return {
        "last_scan": "2026-03-12T10:00:00Z",
        "issues": {
            "review::new": {
                "id": "review::new",
                "status": "open",
                "detector": "review",
                "summary": "Imported review issue",
                "detail": {"dimension": "naming"},
            },
        },
    }


def test_first_cycle_guardrail_status_is_stale_without_baseline() -> None:
    result = triage_guardrail_status(
        plan=_first_cycle_plan(),
        state=_first_cycle_state(),
    )

    assert result.is_stale is True
    assert result.pending_behind_objective_backlog is False
    assert result.new_ids == {"review::new"}


def test_first_cycle_banner_fires_without_baseline() -> None:
    messages = triage_guardrail_messages(
        plan=_first_cycle_plan(),
        state=_first_cycle_state(),
    )

    assert any("not yet triaged" in msg for msg in messages)
    assert any(msg.startswith("TRIAGE RECOMMENDED") for msg in messages)

    stream = io.StringIO()
    assert print_triage_guardrail_info(
        plan=_first_cycle_plan(),
        state=_first_cycle_state(),
        stream=stream,
    ) is True
    assert "TRIAGE RECOMMENDED" in stream.getvalue()


def test_no_banner_without_review_issues_on_first_cycle() -> None:
    state = {
        "last_scan": "2026-03-12T10:00:00Z",
        "issues": {
            "obj::1": {
                "id": "obj::1",
                "status": "open",
                "detector": "complexity",
                "summary": "Objective only",
            },
        },
    }

    result = triage_guardrail_status(plan=_first_cycle_plan(), state=state)

    assert result.is_stale is False
    assert triage_guardrail_messages(plan=_first_cycle_plan(), state=state) == []
    require_triage_current_or_exit(state=state, plan=_first_cycle_plan(), patterns=["obj::1"])


def test_no_banner_after_triage_completed_for_open_ids() -> None:
    plan = _first_cycle_plan()
    plan["epic_triage_meta"] = {"triaged_ids": ["review::new"]}

    assert triage_guardrail_messages(plan=plan, state=_first_cycle_state()) == []
    require_triage_current_or_exit(state=_first_cycle_state(), plan=plan, patterns=["review::new"])


def test_require_triage_current_blocks_first_cycle_review_resolve() -> None:
    with pytest.raises(CommandError) as exc_info:
        require_triage_current_or_exit(
            state=_first_cycle_state(),
            plan=_first_cycle_plan(),
            patterns=["review::new"],
            attest="",
        )

    assert "have not been triaged" in str(exc_info.value)
    assert exc_info.value.exit_code == 3

def test_triage_state_line_pending_behind_objective_backlog() -> None:
    line = triage_state_line(
        plan=_pending_triage_plan(), state=_pending_triage_state()
    )

    assert line == (
        "Phase: execute \u00b7 triage: pending behind objective backlog "
        "(1 new review item) \u2014 amussis plan triage"
    )


def test_triage_state_line_first_cycle_not_run_this_cycle() -> None:
    line = triage_state_line(plan=_first_cycle_plan(), state=_first_cycle_state())

    assert line == (
        "Phase: execute \u00b7 triage: not run this cycle (1 review item) "
        "\u2014 amussis plan triage"
    )


def test_triage_state_line_empty_when_triage_current() -> None:
    objective_only = {
        "issues": {
            "obj::1": {
                "id": "obj::1",
                "status": "open",
                "detector": "complexity",
                "summary": "Objective only",
            },
        }
    }
    assert triage_state_line(plan=_first_cycle_plan(), state=objective_only) == ""

    plan = _first_cycle_plan()
    plan["epic_triage_meta"] = {"triaged_ids": ["review::new"]}
    assert triage_state_line(plan=plan, state=_first_cycle_state()) == ""


def test_print_triage_state_line_prints_only_when_pending() -> None:
    stream = io.StringIO()
    assert (
        print_triage_state_line(
            plan=_pending_triage_plan(),
            state=_pending_triage_state(),
            stream=stream,
        )
        is True
    )
    assert "triage: pending behind objective backlog (1 new review item)" in (
        stream.getvalue()
    )

    stream = io.StringIO()
    assert (
        print_triage_state_line(plan=_first_cycle_plan(), state={"issues": {}}, stream=stream)
        is False
    )
    assert stream.getvalue() == ""
