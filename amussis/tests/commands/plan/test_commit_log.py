"""Tests for plan commit-log command handlers using realistic plan data."""

from __future__ import annotations

import argparse
from types import SimpleNamespace

import pytest

from amussis.base.exception_sets import PlanGateBlockedError, UsageError
from amussis.base.runtime_state import runtime_scope

import amussis.app.commands.plan.commit_log.dispatch as commit_log_mod


def _git_context(
    *,
    available: bool = True,
    branch: str = "feat/cleanup",
    head_sha: str = "abc1234567890",
    has_uncommitted: bool | None = None,
) -> SimpleNamespace:
    normalized_branch = str(branch).strip() or "feat/cleanup"
    normalized_head_sha = str(head_sha).strip() or "abc1234567890"
    normalized_head_sha = normalized_head_sha[:40]
    return SimpleNamespace(
        available=bool(available),
        branch=normalized_branch,
        head_sha=normalized_head_sha,
        has_uncommitted=has_uncommitted,
    )


def _base_plan(
    *,
    uncommitted: list[str] | None = None,
    commit_log: list[dict] | None = None,
    queue_order: list[str] | None = None,
) -> dict:
    return {
        "uncommitted_issues": list(uncommitted or []),
        "commit_log": list(commit_log or []),
        "queue_order": queue_order or [],
        "execution_log": [],
    }


def _record_args(
    *,
    sha: str | None = None,
    branch: str | None = None,
    note: str | None = None,
    only: list[str] | None = None,
) -> argparse.Namespace:
    normalized_only = [
        pattern.strip()
        for pattern in (only or [])
        if isinstance(pattern, str) and pattern.strip()
    ]
    return argparse.Namespace(
        sha=(sha.strip() if isinstance(sha, str) else sha),
        branch=(branch.strip() if isinstance(branch, str) else branch),
        note=(note.strip() if isinstance(note, str) else note),
        only=normalized_only or None,
    )


def _history_args(*, top: int = 10) -> argparse.Namespace:
    return argparse.Namespace(top=top)


@pytest.fixture
def stub_dispatch(monkeypatch):
    """Install in-memory dispatch I/O seams for dispatch tests.

    Returns an installer that patches config/plan/git/colorize boundaries for
    *plan*. With ``update_pr=True`` PR-body refreshes record on the returned
    list; otherwise any refresh fails the test.
    """
    saved: list[dict] = []
    pr_updates: list[object] = []

    def install(
        plan: dict,
        *,
        config: dict | None = None,
        update_pr: bool = False,
    ) -> list[object]:
        monkeypatch.setattr(commit_log_mod, "load_config", lambda: config or {})
        monkeypatch.setattr(commit_log_mod, "load_plan", lambda: plan)
        monkeypatch.setattr(commit_log_mod, "detect_git_context", lambda: _git_context())
        monkeypatch.setattr(commit_log_mod, "save_plan", lambda p: saved.append(p))
        if update_pr:
            monkeypatch.setattr(
                commit_log_mod, "_maybe_update_pr_body", pr_updates.append
            )
        else:
            monkeypatch.setattr(
                commit_log_mod,
                "_maybe_update_pr_body",
                lambda p: pytest.fail("PR body updated without --update-pr"),
            )
        monkeypatch.setattr(commit_log_mod, "colorize", lambda t, _s: t)
        return pr_updates

    return install


def test_dispatch_warns_when_disabled(monkeypatch, capsys) -> None:
    monkeypatch.setattr(commit_log_mod, "load_config", lambda: {"commit_tracking_enabled": False})
    monkeypatch.setattr(commit_log_mod, "colorize", lambda t, _s: t)

    commit_log_mod.cmd_commit_log_dispatch(argparse.Namespace(commit_log_action=None))

    out = capsys.readouterr().out
    assert "Commit tracking is disabled" in out


def test_dispatch_no_action_shows_status(monkeypatch, capsys) -> None:
    plan = _base_plan(uncommitted=["smells::a.py::fn"])
    monkeypatch.setattr(commit_log_mod, "load_config", lambda: {})
    monkeypatch.setattr(commit_log_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(commit_log_mod, "detect_git_context", lambda: _git_context())
    monkeypatch.setattr(commit_log_mod, "colorize", lambda t, _s: t)

    commit_log_mod.cmd_commit_log_dispatch(argparse.Namespace(commit_log_action=None))

    out = capsys.readouterr().out
    assert "Commit Tracking Status" in out
    assert "Uncommitted:  1 issue(s)" in out
    assert "smells::a.py::fn" in out


def test_dispatch_routes_record_action(monkeypatch, capsys) -> None:
    """Dispatch with action='record' routes to the record handler."""
    plan = _base_plan(uncommitted=["smells::a.py::fn"])
    saved: list[dict] = []

    monkeypatch.setattr(commit_log_mod, "load_config", lambda: {})
    monkeypatch.setattr(commit_log_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(commit_log_mod, "detect_git_context", lambda: _git_context())
    monkeypatch.setattr(commit_log_mod, "save_plan", lambda p: saved.append(p))
    monkeypatch.setattr(commit_log_mod, "colorize", lambda t, _s: t)

    args = argparse.Namespace(
        commit_log_action="record", sha=None, branch=None, note=None, only=None,
    )
    commit_log_mod.cmd_commit_log_dispatch(args)

    out = capsys.readouterr().out
    assert "Recorded commit" in out
    assert saved
    assert len(saved) == 1


def test_dispatch_record_updates_pr_body_after_success(stub_dispatch, capsys) -> None:
    """An explicit --update-pr refreshes the PR body exactly once.

    Pins the opt-in post-record call: the record handler raises on every
    failure path, so dispatch must not gate the refresh on a returned flag,
    and must not run it without the operator's flag.
    """
    plan = _base_plan(uncommitted=["smells::a.py::fn"])
    pr_updates = stub_dispatch(plan, update_pr=True)

    args = argparse.Namespace(
        commit_log_action="record", sha=None, branch=None, note=None, only=None,
        update_pr=True,
    )
    commit_log_mod.cmd_commit_log_dispatch(args)

    assert pr_updates == [plan]


def test_dispatch_record_leaves_pr_alone_without_update_flag(
    stub_dispatch, capsys
) -> None:
    """A record run never touches the network unless the operator asked for it."""
    plan = _base_plan(uncommitted=["smells::a.py::fn"])
    stub_dispatch(plan, config={"commit_pr": 42})

    args = argparse.Namespace(
        commit_log_action="record", sha=None, branch=None, note=None, only=None,
    )
    commit_log_mod.cmd_commit_log_dispatch(args)

    assert "--update-pr" in capsys.readouterr().out


def test_dispatch_record_failure_skips_pr_body_update(monkeypatch, capsys) -> None:
    """A refused record (nothing to record) never refreshes the PR body."""
    plan = _base_plan()

    monkeypatch.setattr(commit_log_mod, "load_config", lambda: {})
    monkeypatch.setattr(commit_log_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(
        commit_log_mod,
        "_maybe_update_pr_body",
        lambda p: pytest.fail("PR body updated despite refused record"),
    )
    monkeypatch.setattr(commit_log_mod, "colorize", lambda t, _s: t)

    args = argparse.Namespace(
        commit_log_action="record", sha=None, branch=None, note=None, only=None,
        update_pr=True,
    )
    with pytest.raises(Exception):
        commit_log_mod.cmd_commit_log_dispatch(args)


def test_status_shows_git_info(monkeypatch, capsys) -> None:
    monkeypatch.setattr(commit_log_mod, "detect_git_context", lambda: _git_context())
    monkeypatch.setattr(commit_log_mod, "load_config", lambda: {})
    monkeypatch.setattr(commit_log_mod, "colorize", lambda t, _s: t)

    plan = _base_plan(uncommitted=["a::b", "c::d"])
    commit_log_mod._cmd_commit_log_status(plan)

    out = capsys.readouterr().out
    assert "Branch:  feat/cleanup" in out
    assert "HEAD:    abc1234567890" in out
    assert "Uncommitted:  2 issue(s)" in out


def test_status_shows_cleanliness_not_measured(monkeypatch, capsys) -> None:
    """``has_uncommitted=None`` reads as not measured, never clean."""
    monkeypatch.setattr(commit_log_mod, "detect_git_context", lambda: _git_context())
    monkeypatch.setattr(commit_log_mod, "load_config", lambda: {})
    monkeypatch.setattr(commit_log_mod, "colorize", lambda t, _s: t)

    commit_log_mod._cmd_commit_log_status(_base_plan())

    out = capsys.readouterr().out
    assert "Working-tree cleanliness: not measured" in out
    assert "Working tree has uncommitted changes" not in out


def test_status_shows_uncommitted_working_tree_when_measured(
    monkeypatch, capsys
) -> None:
    monkeypatch.setattr(
        commit_log_mod,
        "detect_git_context",
        lambda: _git_context(has_uncommitted=True),
    )
    monkeypatch.setattr(commit_log_mod, "load_config", lambda: {})
    monkeypatch.setattr(commit_log_mod, "colorize", lambda t, _s: t)

    commit_log_mod._cmd_commit_log_status(_base_plan())

    out = capsys.readouterr().out
    assert "Working tree has uncommitted changes" in out
    assert "not measured" not in out


def test_status_git_not_available(monkeypatch, capsys) -> None:
    monkeypatch.setattr(commit_log_mod, "detect_git_context", lambda: _git_context(available=False))
    monkeypatch.setattr(commit_log_mod, "load_config", lambda: {})
    monkeypatch.setattr(commit_log_mod, "colorize", lambda t, _s: t)

    commit_log_mod._cmd_commit_log_status(_base_plan())

    out = capsys.readouterr().out
    assert "Git: not available" in out


def test_status_shows_pr_number(monkeypatch, capsys) -> None:
    monkeypatch.setattr(commit_log_mod, "detect_git_context", lambda: _git_context())
    monkeypatch.setattr(commit_log_mod, "load_config", lambda: {"commit_pr": 42})
    monkeypatch.setattr(commit_log_mod, "colorize", lambda t, _s: t)

    commit_log_mod._cmd_commit_log_status(_base_plan())

    out = capsys.readouterr().out
    assert "PR:      #42" in out


def test_status_shows_committed_summary(monkeypatch, capsys) -> None:
    monkeypatch.setattr(commit_log_mod, "detect_git_context", lambda: _git_context())
    monkeypatch.setattr(commit_log_mod, "load_config", lambda: {})
    monkeypatch.setattr(commit_log_mod, "colorize", lambda t, _s: t)

    plan = _base_plan(commit_log=[
        {"sha": "aaa", "issue_ids": ["x::1", "x::2"]},
        {"sha": "bbb", "issue_ids": ["y::1"]},
    ])
    commit_log_mod._cmd_commit_log_status(plan)

    out = capsys.readouterr().out
    assert "Committed:    3 issue(s) in 2 commit(s)" in out


def test_status_empty_shows_hint(monkeypatch, capsys) -> None:
    monkeypatch.setattr(commit_log_mod, "detect_git_context", lambda: _git_context())
    monkeypatch.setattr(commit_log_mod, "load_config", lambda: {})
    monkeypatch.setattr(commit_log_mod, "colorize", lambda t, _s: t)

    commit_log_mod._cmd_commit_log_status(_base_plan())

    out = capsys.readouterr().out
    assert "No commit tracking data yet" in out


def test_record_all_uncommitted(monkeypatch, capsys) -> None:
    """Record without --only moves all uncommitted issues to commit_log."""
    plan = _base_plan(uncommitted=["a::1", "b::2", "c::3"])
    saved: list[dict] = []

    monkeypatch.setattr(commit_log_mod, "detect_git_context", lambda: _git_context())
    monkeypatch.setattr(commit_log_mod, "save_plan", lambda p: saved.append(p))
    monkeypatch.setattr(commit_log_mod, "load_config", lambda: {"commit_pr": 0})
    monkeypatch.setattr(commit_log_mod, "colorize", lambda t, _s: t)

    commit_log_mod._cmd_commit_log_record(_record_args(), plan)

    out = capsys.readouterr().out
    assert "Recorded commit" in out
    assert "3 issue(s)" in out

    assert len(plan["commit_log"]) == 1
    assert plan["uncommitted_issues"] == []
    assert set(plan["commit_log"][0]["issue_ids"]) == {"a::1", "b::2", "c::3"}


def test_record_with_only_filter(monkeypatch, capsys) -> None:
    """Record with --only only records matching issues."""
    plan = _base_plan(uncommitted=["smells::a.py::fn", "unused::b.py::x", "smells::c.py::g"])
    saved: list[dict] = []

    monkeypatch.setattr(commit_log_mod, "detect_git_context", lambda: _git_context())
    monkeypatch.setattr(commit_log_mod, "save_plan", lambda p: saved.append(p))
    monkeypatch.setattr(commit_log_mod, "load_config", lambda: {"commit_pr": 0})
    monkeypatch.setattr(commit_log_mod, "colorize", lambda t, _s: t)

    commit_log_mod._cmd_commit_log_record(
        _record_args(only=["smells::*"]), plan,
    )

    out = capsys.readouterr().out
    assert "2 issue(s)" in out

    assert plan["uncommitted_issues"] == ["unused::b.py::x"]
    assert len(plan["commit_log"]) == 1
    assert set(plan["commit_log"][0]["issue_ids"]) == {"smells::a.py::fn", "smells::c.py::g"}


def test_record_no_uncommitted_warns(monkeypatch, capsys) -> None:
    """Record with empty uncommitted list is refused exit 3.

    Pins the defective 0-exit implicitly: updates the old warning pin —
    nothing-to-record now raises PlanGateBlockedError with a remedy.
    """
    plan = _base_plan()

    monkeypatch.setattr(commit_log_mod, "detect_git_context", lambda: _git_context())
    monkeypatch.setattr(commit_log_mod, "colorize", lambda t, _s: t)

    with pytest.raises(PlanGateBlockedError) as exc_info:
        commit_log_mod._cmd_commit_log_record(_record_args(), plan)

    assert exc_info.value.exit_code == 3
    assert "Nothing to record" in str(exc_info.value)
    assert "amussis next" in str(exc_info.value)
    assert plan["commit_log"] == []


def test_record_only_no_match_raises_usage_error(monkeypatch, capsys) -> None:
    """Record with --only that matches nothing refuses with exit 2."""
    plan = _base_plan(uncommitted=["smells::a.py::fn"])

    monkeypatch.setattr(commit_log_mod, "detect_git_context", lambda: _git_context())
    monkeypatch.setattr(commit_log_mod, "colorize", lambda t, _s: t)

    with pytest.raises(UsageError, match="No uncommitted issues match --only"):
        commit_log_mod._cmd_commit_log_record(
            _record_args(only=["nonexistent::*"]), plan,
        )

    captured = capsys.readouterr()
    assert captured.out == ""
    assert plan["commit_log"] == []


def test_record_explicit_sha_and_branch(monkeypatch, capsys) -> None:
    """Explicit --sha and --branch override git detection."""
    plan = _base_plan(uncommitted=["a::1"])
    saved: list[dict] = []

    monkeypatch.setattr(commit_log_mod, "detect_git_context", lambda: _git_context(available=False))
    monkeypatch.setattr(commit_log_mod, "save_plan", lambda p: saved.append(p))
    monkeypatch.setattr(commit_log_mod, "load_config", lambda: {"commit_pr": 0})
    monkeypatch.setattr(commit_log_mod, "colorize", lambda t, _s: t)

    commit_log_mod._cmd_commit_log_record(
        _record_args(sha="deadbeef", branch="manual-branch"), plan,
    )

    assert plan["commit_log"][0]["sha"] == "deadbeef"
    assert plan["commit_log"][0]["branch"] == "manual-branch"


def test_record_appends_execution_log(monkeypatch, capsys) -> None:
    """Record appends an entry to the execution log via append_log_entry."""
    plan = _base_plan(uncommitted=["a::1"])

    monkeypatch.setattr(commit_log_mod, "detect_git_context", lambda: _git_context())
    monkeypatch.setattr(commit_log_mod, "save_plan", lambda p: None)
    monkeypatch.setattr(commit_log_mod, "load_config", lambda: {"commit_pr": 0})
    monkeypatch.setattr(commit_log_mod, "colorize", lambda t, _s: t)

    commit_log_mod._cmd_commit_log_record(_record_args(note="first fix"), plan)

    log = plan.get("execution_log", [])
    assert len(log) == 1
    assert log[0]["action"] == "commit_record"
    assert log[0]["note"] == "first fix"
    assert "a::1" in log[0]["issue_ids"]


def test_record_with_note_shows_note(monkeypatch, capsys) -> None:
    plan = _base_plan(uncommitted=["a::1"])

    monkeypatch.setattr(commit_log_mod, "detect_git_context", lambda: _git_context())
    monkeypatch.setattr(commit_log_mod, "save_plan", lambda p: None)
    monkeypatch.setattr(commit_log_mod, "load_config", lambda: {"commit_pr": 0})
    monkeypatch.setattr(commit_log_mod, "colorize", lambda t, _s: t)

    commit_log_mod._cmd_commit_log_record(_record_args(note="import cleanup"), plan)

    out = capsys.readouterr().out
    assert "Note: import cleanup" in out


def test_record_no_git_no_sha_raises_usage_error(monkeypatch, capsys) -> None:
    """Without git and without --sha, record refuses with exit 2."""
    plan = _base_plan(uncommitted=["a::1"])

    monkeypatch.setattr(commit_log_mod, "detect_git_context", lambda: _git_context(available=False))
    monkeypatch.setattr(commit_log_mod, "colorize", lambda t, _s: t)

    with pytest.raises(UsageError, match="Cannot detect HEAD"):
        commit_log_mod._cmd_commit_log_record(_record_args(), plan)

    captured = capsys.readouterr()
    assert captured.out == ""
    assert plan["commit_log"] == []


def test_history_empty(monkeypatch, capsys) -> None:
    monkeypatch.setattr(commit_log_mod, "colorize", lambda t, _s: t)

    commit_log_mod._cmd_commit_log_history(_history_args(), _base_plan())

    out = capsys.readouterr().out
    assert "No commits recorded yet" in out


def test_history_shows_records(monkeypatch, capsys) -> None:
    monkeypatch.setattr(commit_log_mod, "colorize", lambda t, _s: t)

    plan = _base_plan(commit_log=[
        {
            "sha": "abc1234567890",
            "branch": "feat/cleanup",
            "issue_ids": ["smells::a.py::fn", "unused::b.py::x"],
            "note": "first batch",
            "recorded_at": "2026-03-04T10:00:00Z",
        },
        {
            "sha": "def5678901234",
            "branch": "feat/cleanup",
            "issue_ids": ["smells::c.py::g"],
            "note": "",
            "recorded_at": "2026-03-04T11:00:00Z",
        },
    ])
    commit_log_mod._cmd_commit_log_history(_history_args(), plan)

    out = capsys.readouterr().out
    assert "Commit History" in out
    assert "abc1234" in out
    assert "(feat/cleanup)" in out
    assert "2 issue(s)" in out
    assert "smells::a.py::fn" in out
    assert "Note: first batch" in out
    assert "def5678" in out
    assert "1 issue(s)" in out


def test_history_top_limits(monkeypatch, capsys) -> None:
    """--top limits how many records are shown."""
    monkeypatch.setattr(commit_log_mod, "colorize", lambda t, _s: t)

    records = [
        {"sha": f"sha{i:010d}", "branch": "main", "issue_ids": [f"x::{i}"], "note": "", "recorded_at": ""}
        for i in range(5)
    ]
    plan = _base_plan(commit_log=records)
    commit_log_mod._cmd_commit_log_history(_history_args(top=2), plan)

    out = capsys.readouterr().out
    lines = out.strip().split("\n")
    issue_lines = [l for l in lines if "x::" in l]
    assert len(issue_lines) == 2
    assert "x::4" in out
    assert "x::3" in out
    assert "x::0" not in out


def test_pr_body_no_commits(monkeypatch, capsys) -> None:
    monkeypatch.setattr(commit_log_mod, "load_state", lambda: {"issues": {}})

    commit_log_mod._cmd_commit_log_pr(_base_plan())

    out = capsys.readouterr().out
    assert "No commits recorded yet" in out


def test_pr_body_with_commits(monkeypatch, capsys) -> None:
    monkeypatch.setattr(commit_log_mod, "load_state", lambda: {
        "issues": {
            "smells::a.py::fn": {"summary": "Long function in parser"},
        },
    })

    plan = _base_plan(commit_log=[
        {
            "sha": "abc1234567890",
            "branch": "main",
            "issue_ids": ["smells::a.py::fn"],
            "note": "cleanup",
            "recorded_at": "2026-03-04T10:00:00Z",
        },
    ])
    commit_log_mod._cmd_commit_log_pr(plan)

    out = capsys.readouterr().out
    assert "## Code Health Improvements" in out
    assert "**abc1234**" in out
    assert "cleanup" in out
    assert "smells::a.py::fn" in out
    assert "Long function in parser" in out
    assert "1 issue resolved across 1 commit" in out


def test_pr_body_state_load_failure(monkeypatch, capsys) -> None:
    """If load_state fails, PR body still renders with empty state."""
    monkeypatch.setattr(commit_log_mod, "load_state", lambda: (_ for _ in ()).throw(OSError("no state")))

    plan = _base_plan(commit_log=[
        {"sha": "aaa", "issue_ids": ["x::1"], "note": "", "recorded_at": ""},
    ])
    commit_log_mod._cmd_commit_log_pr(plan)

    out = capsys.readouterr().out
    assert "## Code Health Improvements" in out
    assert "x::1" in out


def _dispatch_record_with_pr(monkeypatch, *, untrusted: bool, allowed) -> list:
    """Run a real record dispatch and return the gh writes it performed.

    The operator flags go through the dispatch entry point, the production
    path -- not a hand-injected runtime context.
    """
    plan = _base_plan(uncommitted=["smells::a.py::fn"])
    calls: list[tuple[int, str]] = []

    monkeypatch.setattr(commit_log_mod, "load_config", lambda: {"commit_pr": 42})
    monkeypatch.setattr(commit_log_mod, "load_plan", lambda: plan)
    monkeypatch.setattr(commit_log_mod, "detect_git_context", lambda: _git_context())
    monkeypatch.setattr(commit_log_mod, "save_plan", lambda p: None)
    monkeypatch.setattr(commit_log_mod, "load_state", lambda: {})
    monkeypatch.setattr(
        commit_log_mod, "generate_pr_body", lambda plan, state: "body"
    )
    monkeypatch.setattr(
        commit_log_mod,
        "update_pr_body",
        lambda pr, body: calls.append((pr, body)) or True,
    )
    monkeypatch.setattr(commit_log_mod, "colorize", lambda t, _s: t)

    args = argparse.Namespace(
        commit_log_action="record", sha=None, branch=None, note=None, only=None,
        update_pr=True, untrusted_project=untrusted, allow_tool_execution=allowed,
    )
    with runtime_scope():
        commit_log_mod.cmd_commit_log_dispatch(args)
    return calls


def test_pr_update_runs_for_a_trusted_project(monkeypatch) -> None:
    assert _dispatch_record_with_pr(
        monkeypatch, untrusted=False, allowed=None
    ) == [(42, "body")]


def test_pr_update_refused_for_an_untrusted_project(monkeypatch, capsys) -> None:
    """Kills: an untrusted scanned repository steering a gh network write.

    The refusal must key off the operator's ``--untrusted-project`` flag on
    the real dispatch path, not off a runtime context a test injected.
    """
    calls = _dispatch_record_with_pr(monkeypatch, untrusted=True, allowed=None)

    assert calls == []
    assert "PR update skipped" in capsys.readouterr().err


def test_pr_update_allowed_with_the_network_capability(monkeypatch) -> None:
    calls = _dispatch_record_with_pr(
        monkeypatch, untrusted=True, allowed=["network"]
    )

    assert calls == [(42, "body")]
