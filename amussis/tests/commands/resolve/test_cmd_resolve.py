"""Tests for amussis.app.commands.resolve — resolve/ignore command logic."""

import argparse
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.app.commands.helpers.command_runtime as command_runtime_mod
import amussis.app.commands.resolve.cmd as resolve_mod
import amussis.app.commands.resolve.output as resolve_output_mod
import amussis.app.commands.suppress as suppress_mod
import amussis.app.commands.helpers.state_persistence as state_persistence_mod
import amussis.engine.plan_state as plan_mod
import amussis.intelligence.narrative.core as narrative_mod
import amussis.state as state_mod
from amussis.app.commands.resolve.cmd import cmd_resolve
from amussis.app.commands.suppress import cmd_suppress
from amussis.app.commands.helpers.attestation import validate_attestation
from amussis.base.exception_sets import CommandError, UsageError


@pytest.fixture(autouse=True)
def _isolate_plan(monkeypatch):
    """Prevent resolve tests from touching the real .amussis/plan.json."""
    monkeypatch.setattr(plan_mod, "has_living_plan", lambda: False)


def _patch_locked_state(monkeypatch, state: dict) -> None:
    """Point the resolve write door at an in-memory document.

    ``cmd_resolve`` commits through ``mutate_state_or_exit``; the tests drive the
    real mutator against a fixture document instead of a state file.
    """
    monkeypatch.setattr(resolve_mod, "load_state_preview", lambda _path: state)
    monkeypatch.setattr(
        resolve_mod,
        "mutate_state_or_exit",
        lambda fn, _state_file, **_kwargs: fn(state),
    )


@pytest.fixture
def resolve_io_stubs(monkeypatch):
    """Point resolve at a fake state path and stub query/narrative output."""
    monkeypatch.setattr(resolve_mod, "state_path", lambda _args: "/tmp/fake.json")
    monkeypatch.setattr(
        resolve_output_mod, "_write_resolve_query_entry", lambda _ctx: None
    )
    monkeypatch.setattr(resolve_output_mod, "resolve_lang", lambda _args: None)
    monkeypatch.setattr(
        narrative_mod,
        "compute_narrative",
        lambda *_a, **_kw: {"milestone": None},
    )


@pytest.fixture
def resolve_silent_display(monkeypatch):
    """Silence resolve's score, guidance and next-step output side effects."""
    monkeypatch.setattr(
        resolve_output_mod, "show_score_with_plan_context", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        resolve_output_mod, "render_commit_guidance", lambda *_a, **_k: None
    )
    monkeypatch.setattr(
        resolve_output_mod, "_print_subjective_reset_hint", lambda **_kw: None
    )
    monkeypatch.setattr(
        resolve_output_mod, "_print_next_command", lambda *_args, **_kwargs: ""
    )
    monkeypatch.setattr(
        resolve_output_mod, "print_fixed_next_user_message", lambda **_kwargs: None
    )


@pytest.fixture
def suppress_success_stubs(monkeypatch):
    """Stub suppress's config, state, query and narrative side effects."""
    monkeypatch.setattr(state_mod, "remove_ignored_issues", lambda state, pattern: 0)
    monkeypatch.setattr(suppress_mod, "save_config_or_exit", lambda _config: None)
    monkeypatch.setattr(
        suppress_mod,
        "mutate_state_or_exit",
        lambda _fn, _state_file, **_kwargs: (None, 0, {}),
    )
    monkeypatch.setattr(
        suppress_mod, "show_score_with_plan_context", lambda *_a, **_k: None
    )
    monkeypatch.setattr(suppress_mod, "check_config_staleness", lambda _config: None)
    monkeypatch.setattr(suppress_mod, "resolve_lang", lambda args: None)
    monkeypatch.setattr(
        suppress_mod.narrative_mod, "compute_narrative", lambda *_a, **_k: {}
    )
    monkeypatch.setattr(suppress_mod, "write_query", lambda _payload: None)


class TestCmdResolve:
    """Test resolve command with mocked state layer."""

    def test_fixed_without_attestation_exits(self, monkeypatch, capsys):
        monkeypatch.setattr(resolve_mod, "state_path", lambda a: "/tmp/fake.json")

        class FakeArgs:
            status = "fixed"
            note = "Refactored the module to use proper dependency injection patterns"
            attest = None
            patterns = ["test::a.ts::foo"]
            lang = None
            path = "."

        with pytest.raises(CommandError) as exc_info:
            cmd_resolve(FakeArgs())
        assert exc_info.value.exit_code == 2
        err = capsys.readouterr().err
        assert "Manual resolve requires a non-empty --attest" in err

    def test_fixed_with_incomplete_attestation_exits(self, monkeypatch, capsys):
        monkeypatch.setattr(resolve_mod, "state_path", lambda a: "/tmp/fake.json")

        class FakeArgs:
            status = "fixed"
            note = "Refactored the module to use proper dependency injection patterns"
            attest = "   "
            patterns = ["test::a.ts::foo"]
            lang = None
            path = "."

        with pytest.raises(CommandError) as exc_info:
            cmd_resolve(FakeArgs())
        assert exc_info.value.exit_code == 2
        err = capsys.readouterr().err
        assert "requires a non-empty --attest" in err

    def test_resolve_absent_state_no_match_refuses_before_locking(
        self, monkeypatch, tmp_path
    ):
        """An absent-state refusal must not create the state dir or lock."""
        state_file = tmp_path / ".amussis" / "state.json"
        monkeypatch.setattr(resolve_mod, "state_path", lambda _args: state_file)
        monkeypatch.setattr(
            resolve_mod,
            "mutate_state_or_exit",
            lambda *_a, **_k: pytest.fail("refusal reached the state write door"),
        )

        class FakeArgs:
            status = "fixed"
            note = "Refactored the module to use proper dependency injection patterns"
            attest = "I have actually fixed this and I am not gaming the score."
            patterns = ["nonexistent"]
            lang = None
            path = "."
            _resolve_preflight_done = True

        with pytest.raises(UsageError) as exc_info:
            cmd_resolve(FakeArgs())

        assert "No open issues matching: nonexistent" in str(exc_info.value)
        assert not state_file.parent.exists()

    def test_preflight_real_resolve_refuses_protected_target_without_mutation(
        self, monkeypatch
    ):
        from amussis.app.commands.resolve.cmd import preflight_real_resolve
        from amussis.app.commands.resolve.plan_load import (
            DegradedPlanWarningState,
            ResolvePlanAccess,
        )
        from amussis.base.exception_sets import PlanGateBlockedError
        from amussis.engine._state.schema import empty_state
        from amussis.engine.contracts.issues import make_issue

        state = empty_state()
        held = make_issue(
            "review",
            "src/held.py",
            "held",
            tier=2,
            confidence="high",
            summary="held review item",
        )
        state["work_items"] = {held["id"]: held}
        state["plan"] = {
            "queue_order": [held["id"]],
            "epic_triage_meta": {
                "protected_review_issue_ids": [held["id"]]
            },
        }
        monkeypatch.setattr(
            resolve_mod,
            "load_resolve_plan_access",
            lambda: ResolvePlanAccess(
                plan=state["plan"],
                degraded=False,
                error_kind=None,
                warning_state=DegradedPlanWarningState(),
            ),
        )
        args = argparse.Namespace(
            patterns=[held["id"]],
            status="fixed",
            verdict=None,
            verdict_reason=None,
            note="Refactored the module to use proper dependency injection patterns",
            attest="I have actually fixed this and I am not gaming the score.",
            force_resolve=False,
            state=None,
            lang=None,
            path=None,
            exclude=None,
        )

        with pytest.raises(PlanGateBlockedError) as exc_info:
            preflight_real_resolve(state, args)

        assert held["id"] in str(exc_info.value)
        assert state["work_items"][held["id"]]["status"] == "open"

    def test_resolve_no_matches_exits_usage_error(self, monkeypatch, capsys):
        """A zero-match resolve is a usage error, not a silent success.

        ``plan skip`` fixed the same hole (#674): printing a warning and
        exiting 0 lets a script mistake "your pattern matched nothing" for a
        completed fix. The README files an unknown pattern under exit 2.
        """
        monkeypatch.setattr(resolve_mod, "state_path", lambda a: "/tmp/fake.json")
        monkeypatch.setattr(resolve_mod, "require_triage_current_or_exit", lambda **kwargs: None)

        fake_state = {
            "issues": {},
            "overall_score": 50,
            "objective_score": 48,
            "strict_score": 40,
            "stats": {},
            "scan_count": 1,
            "last_scan": "2025-01-01",
        }
        _patch_locked_state(monkeypatch, fake_state)
        monkeypatch.setattr(
            state_mod,
            "resolve_issues",
            lambda state, pattern, status, note, **kwargs: [],
        )

        class FakeArgs:
            status = "fixed"
            note = "Refactored the module to use proper dependency injection patterns"
            attest = "I have actually fixed this and I am not gaming the score."
            patterns = ["nonexistent"]
            lang = None
            path = "."

        with pytest.raises(UsageError) as exc_info:
            cmd_resolve(FakeArgs())
        assert exc_info.value.exit_code == 2
        assert "No open issues matching: nonexistent" in str(exc_info.value)

    def test_resolve_successful(self, monkeypatch, capsys, resolve_io_stubs):
        """Resolving issues should print a success message."""
        monkeypatch.setattr(resolve_mod, "require_triage_current_or_exit", lambda **kwargs: None)

        fake_state = {
            "issues": {"f1": {"status": "fixed"}},
            "overall_score": 60,
            "objective_score": 58,
            "strict_score": 50,
            "verified_strict_score": 49,
            "stats": {},
            "scan_count": 1,
            "last_scan": "2025-01-01",
        }
        _patch_locked_state(monkeypatch, fake_state)
        monkeypatch.setattr(
            state_mod,
            "resolve_issues",
            lambda state, pattern, status, note, **kwargs: ["f1"],
        )

        class FakeArgs:
            status = "fixed"
            note = "Refactored the module to use proper dependency injection patterns"
            attest = "I have actually fixed this and I am not gaming the score."
            patterns = ["f1"]
            lang = None
            path = "."

        cmd_resolve(FakeArgs())
        out = capsys.readouterr().out
        assert "Resolved 1" in out
        assert "Scores:" in out or "Score" in out

    def test_attested_resolve_reattributes_auto_resolved_and_keeps_open_behavior(
        self, monkeypatch, capsys
    ):
        from types import SimpleNamespace

        from amussis.app.commands.resolve.plan_load import (
            DegradedPlanWarningState,
            ResolvePlanAccess,
        )
        from amussis.engine.contracts.issues import make_issue
        from amussis.engine._state.schema import empty_state

        state = empty_state()
        open_issue = make_issue(
            "unused",
            "src/open.py",
            "open",
            tier=2,
            confidence="high",
            summary="open issue",
        )
        auto_issue = make_issue(
            "unused",
            "src/auto.py",
            "auto",
            tier=2,
            confidence="high",
            summary="auto-resolved issue",
        )
        auto_issue["status"] = "auto_resolved"
        auto_issue["note"] = "no longer detected by scan"
        wontfix_issue = make_issue(
            "unused",
            "src/wontfix.py",
            "wontfix",
            tier=2,
            confidence="high",
            summary="accepted debt",
        )
        wontfix_issue["status"] = "wontfix"
        false_positive_issue = make_issue(
            "unused",
            "src/false_positive.py",
            "false-positive",
            tier=2,
            confidence="high",
            summary="false positive",
        )
        false_positive_issue["status"] = "false_positive"
        state["work_items"] = {
            open_issue["id"]: open_issue,
            auto_issue["id"]: auto_issue,
            wontfix_issue["id"]: wontfix_issue,
            false_positive_issue["id"]: false_positive_issue,
        }

        monkeypatch.setattr(resolve_mod, "state_path", lambda _args: "/tmp/fake.json")
        _patch_locked_state(monkeypatch, state)
        monkeypatch.setattr(
            resolve_mod, "require_triage_current_or_exit", lambda **_kwargs: None
        )
        monkeypatch.setattr(resolve_mod, "_check_queue_order_guard", lambda *_a, **_kw: False)
        monkeypatch.setattr(
            resolve_mod,
            "load_resolve_plan_access",
            lambda: ResolvePlanAccess(
                plan=None,
                degraded=False,
                error_kind=None,
                warning_state=DegradedPlanWarningState(),
            ),
        )
        monkeypatch.setattr(
            resolve_mod,
            "update_living_plan_after_resolve",
            lambda **_kwargs: (
                None,
                SimpleNamespace(cluster_name=None, cluster_completed=False),
            ),
        )
        monkeypatch.setattr(
            resolve_output_mod, "show_score_with_plan_context", lambda *_a: None
        )
        monkeypatch.setattr(
            resolve_output_mod, "render_commit_guidance", lambda *_a: None
        )
        monkeypatch.setattr(
            resolve_output_mod, "_print_subjective_reset_hint", lambda **_kw: None
        )
        monkeypatch.setattr(
            resolve_output_mod, "_print_next_command", lambda *_args, **_kwargs: ""
        )
        monkeypatch.setattr(
            resolve_output_mod, "_write_resolve_query_entry", lambda _ctx: None
        )
        monkeypatch.setattr(
            resolve_output_mod, "print_fixed_next_user_message", lambda **_kw: None
        )
        monkeypatch.setattr(resolve_output_mod, "resolve_lang", lambda _args: None)
        monkeypatch.setattr(
            narrative_mod,
            "compute_narrative",
            lambda *_a, **_kw: {"milestone": None},
        )

        note = "Removed both unused names and verified the affected modules still run."
        cmd_resolve(
            argparse.Namespace(
                status="fixed",
                note=note,
                attest=f"I have actually {note} I am not gaming the score.",
                patterns=["unused"],
                force_resolve=False,
                lang=None,
                path=".",
            )
        )

        assert state["work_items"][open_issue["id"]]["status"] == "fixed"
        reattributed = state["work_items"][auto_issue["id"]]
        assert reattributed["status"] == "fixed"
        assert (
            reattributed["resolution_attestation"]["previous_status"]
            == "auto_resolved"
        )
        assert wontfix_issue["status"] == "wontfix"
        assert false_positive_issue["status"] == "false_positive"
        assert "Re-attributed 1 auto-resolved issue(s) as fixed" in capsys.readouterr().out

    def test_auto_resolved_is_not_reattributed_without_attestation(self):
        from amussis.engine.contracts.issues import make_issue
        from amussis.engine._state.schema import empty_state

        state = empty_state()
        issue = make_issue(
            "unused",
            "src/a.py",
            "name",
            tier=2,
            confidence="high",
            summary="unused",
        )
        issue["status"] = "auto_resolved"
        state["work_items"] = {issue["id"]: issue}

        assert state_mod.resolve_issues(
            state,
            issue["id"],
            "fixed",
            note="This note is deliberately long enough to satisfy command requirements.",
            attestation=None,
            reattribute_auto_resolved=True,
        ) == []
        assert issue["status"] == "auto_resolved"

    def test_reopen_without_attestation_allowed(
        self, monkeypatch, capsys, resolve_io_stubs
    ):
        fake_state = {
            "issues": {"f1": {"status": "open"}},
            "overall_score": 60,
            "objective_score": 58,
            "strict_score": 50,
            "verified_strict_score": 49,
            "stats": {},
            "scan_count": 1,
            "last_scan": "2025-01-01",
        }
        _patch_locked_state(monkeypatch, fake_state)
        monkeypatch.setattr(
            state_mod,
            "resolve_issues",
            lambda state, pattern, status, note, **kwargs: ["f1"],
        )

        class FakeArgs:
            status = "open"
            note = "reopened for follow-up"
            attest = None
            patterns = ["f1"]
            lang = None
            path = "."

        cmd_resolve(FakeArgs())
        captured = capsys.readouterr()
        assert "Reopened 1" in captured.out
        assert captured.err == ""

    def test_resolve_save_state_error_exits(self, monkeypatch, capsys):
        monkeypatch.setattr(resolve_mod, "state_path", lambda a: "/tmp/fake.json")
        monkeypatch.setattr(resolve_mod, "require_triage_current_or_exit", lambda **kwargs: None)

        fake_state = {
            "issues": {"f1": {"status": "fixed"}},
            "overall_score": 60,
            "objective_score": 58,
            "strict_score": 50,
            "verified_strict_score": 49,
            "stats": {},
            "scan_count": 1,
            "last_scan": "2025-01-01",
        }
        _patch_locked_state(monkeypatch, fake_state)
        monkeypatch.setattr(
            state_mod,
            "resolve_issues",
            lambda state, pattern, status, note, **kwargs: ["f1"],
        )
        monkeypatch.setattr(
            state_persistence_mod,
            "mutate_state",
            lambda fn, sp, **_kwargs: (_ for _ in ()).throw(OSError("disk full")),
        )
        monkeypatch.setattr(
            resolve_mod,
            "mutate_state_or_exit",
            state_persistence_mod.mutate_state_or_exit,
        )

        class FakeArgs:
            status = "fixed"
            note = "Refactored the module to use proper dependency injection patterns"
            attest = "I have actually fixed this and I am not gaming the score."
            patterns = ["f1"]
            lang = None
            path = "."

        with pytest.raises(CommandError) as exc_info:
            cmd_resolve(FakeArgs())
        assert exc_info.value.exit_code == 1
        assert "could not save state" in exc_info.value.message


    def test_resolve_refuses_protected_review_id_at_gate(self, monkeypatch, capsys):
        """A protected review id refuses the whole batch before mutation.

        ``_resolve_all_patterns`` silently ``continue``d protected ids, so a
        mixed batch reported the rest as success and an all-protected batch
        claimed "no open issues matching" for an issue that exists and is open.
        ``plan resolve`` already refused this set at the gate (exit 3).

        The hold is only in the locked document: the pre-lock plan snapshot
        (used for degraded-mode warnings) predates it, exactly like a
        ``plan protect`` that committed between the snapshot and the lock.
        Deciding the write from that snapshot resolved the pinned issue.
        """
        from amussis.app.commands.resolve.plan_load import (
            DegradedPlanWarningState,
            ResolvePlanAccess,
        )
        from amussis.base.exception_sets import PlanGateBlockedError
        from amussis.engine.contracts.issues import make_issue
        from amussis.engine._state.schema import empty_state

        state = empty_state()
        protected = make_issue(
            "review", "src/protected.py", "held", tier=2,
            confidence="high", summary="protected",
        )
        other = make_issue(
            "smells", "src/other.py", "x", tier=2,
            confidence="high", summary="other",
        )
        state["work_items"] = {protected["id"]: protected, other["id"]: other}

        monkeypatch.setattr(resolve_mod, "state_path", lambda _args: "/tmp/fake.json")
        _patch_locked_state(monkeypatch, state)
        state["plan"] = {
            "queue_order": [protected["id"], other["id"]],
            "epic_triage_meta": {
                "protected_review_issue_ids": [protected["id"]]
            },
        }
        monkeypatch.setattr(
            resolve_mod,
            "load_resolve_plan_access",
            lambda: ResolvePlanAccess(
                plan={"queue_order": [protected["id"], other["id"]]},
                degraded=False,
                error_kind=None,
                warning_state=DegradedPlanWarningState(),
            ),
        )
        monkeypatch.setattr(
            resolve_mod, "require_triage_current_or_exit", lambda **_kwargs: None
        )
        monkeypatch.setattr(
            resolve_mod, "_check_queue_order_guard", lambda *_a, **_kw: False
        )
        monkeypatch.setattr(
            resolve_mod,
            "update_living_plan_after_resolve",
            lambda **_kwargs: (
                None,
                SimpleNamespace(cluster_name=None, cluster_completed=False),
            ),
        )
        monkeypatch.setattr(
            resolve_output_mod, "show_score_with_plan_context", lambda *_a, **_kw: None
        )
        monkeypatch.setattr(
            resolve_output_mod, "render_commit_guidance", lambda *_a, **_kw: None
        )
        monkeypatch.setattr(
            resolve_output_mod, "_print_subjective_reset_hint", lambda **_kw: None
        )
        monkeypatch.setattr(
            resolve_output_mod, "_print_next_command", lambda *_a, **_kw: ""
        )
        monkeypatch.setattr(
            resolve_output_mod, "_write_resolve_query_entry", lambda _ctx: None
        )
        monkeypatch.setattr(
            resolve_output_mod, "print_fixed_next_user_message", lambda **_kw: None
        )
        monkeypatch.setattr(resolve_output_mod, "resolve_lang", lambda _args: None)
        monkeypatch.setattr(
            narrative_mod,
            "compute_narrative",
            lambda *_a, **_kw: {"milestone": None},
        )

        class FakeArgs:
            status = "fixed"
            note = "Refactored the module to use proper dependency injection patterns"
            attest = "I have actually fixed this and I am not gaming the score."
            patterns = [protected["id"], other["id"]]
            lang = None
            path = "."
            force_resolve = True

        with pytest.raises(PlanGateBlockedError) as exc_info:
            cmd_resolve(FakeArgs())
        assert exc_info.value.exit_code == 3
        assert protected["id"] in str(exc_info.value)
        assert state["work_items"][protected["id"]]["status"] == "open"
        assert state["work_items"][other["id"]]["status"] == "open"

    def test_resolve_reports_zero_match_patterns_and_still_exits_zero(
        self, monkeypatch, capsys, resolve_io_stubs, resolve_silent_display
    ):
        """A typo'd pattern in a mixed batch is reported, not silently dropped.

        The union semantics are deliberate: the pattern that matched still
        resolves. What must not happen is exiting 0 with no mention of the
        pattern that matched nothing.
        """
        from amussis.app.commands.resolve.plan_load import (
            DegradedPlanWarningState,
            ResolvePlanAccess,
        )
        from amussis.engine.contracts.issues import make_issue
        from amussis.engine._state.schema import empty_state

        state = empty_state()
        issue = make_issue(
            "unused", "src/open.py", "open", tier=2,
            confidence="high", summary="open issue",
        )
        state["work_items"] = {issue["id"]: issue}

        _patch_locked_state(monkeypatch, state)
        monkeypatch.setattr(
            resolve_mod, "require_triage_current_or_exit", lambda **_kwargs: None
        )
        monkeypatch.setattr(
            resolve_mod,
            "load_resolve_plan_access",
            lambda: ResolvePlanAccess(
                plan=None,
                degraded=False,
                error_kind=None,
                warning_state=DegradedPlanWarningState(),
            ),
        )
        monkeypatch.setattr(
            resolve_mod,
            "update_living_plan_after_resolve",
            lambda **_kwargs: (
                None,
                SimpleNamespace(cluster_name=None, cluster_completed=False),
            ),
        )

        class FakeArgs:
            status = "fixed"
            note = "Refactored the module to use proper dependency injection patterns"
            attest = "I have actually fixed this and I am not gaming the score."
            patterns = [issue["id"], "smells::src/typo.py::nope"]
            lang = None
            path = "."
            force_resolve = False

        cmd_resolve(FakeArgs())

        captured = capsys.readouterr()
        assert "Resolved 1" in captured.out
        assert "smells::src/typo.py::nope" in captured.err
        assert state["work_items"][issue["id"]]["status"] == "fixed"

    def test_resolve_overlapping_patterns_do_not_report_false_zero_match(
        self, monkeypatch, capsys, resolve_io_stubs, resolve_silent_display
    ):
        """A pattern that matched pre-mutation is not a typo.

        Zero-match is computed against the pre-mutation state; deriving it from
        what ``resolve_issues`` returns inside the loop would report the second
        pattern of ``resolve "smells::*" "smells::src/a.py::x"`` as unmatched
        after the glob already fixed it.
        """
        from amussis.app.commands.resolve.plan_load import (
            DegradedPlanWarningState,
            ResolvePlanAccess,
        )
        from amussis.engine.contracts.issues import make_issue
        from amussis.engine._state.schema import empty_state

        state = empty_state()
        issue = make_issue(
            "smells", "src/a.py", "x", tier=2,
            confidence="high", summary="x",
        )
        state["work_items"] = {issue["id"]: issue}

        _patch_locked_state(monkeypatch, state)
        monkeypatch.setattr(
            resolve_mod, "require_triage_current_or_exit", lambda **_kwargs: None
        )
        monkeypatch.setattr(
            resolve_mod,
            "load_resolve_plan_access",
            lambda: ResolvePlanAccess(
                plan=None,
                degraded=False,
                error_kind=None,
                warning_state=DegradedPlanWarningState(),
            ),
        )
        monkeypatch.setattr(
            resolve_mod,
            "update_living_plan_after_resolve",
            lambda **_kwargs: (
                None,
                SimpleNamespace(cluster_name=None, cluster_completed=False),
            ),
        )

        class FakeArgs:
            status = "fixed"
            note = "Refactored the module to use proper dependency injection patterns"
            attest = "I have actually fixed this and I am not gaming the score."
            patterns = ["smells::*", issue["id"]]
            lang = None
            path = "."
            force_resolve = False

        cmd_resolve(FakeArgs())

        captured = capsys.readouterr()
        assert "Resolved 1" in captured.out
        assert captured.err == ""
        assert state["work_items"][issue["id"]]["status"] == "fixed"

    def test_resolve_plan_save_error_exits_one(self, monkeypatch, capsys, tmp_path):
        """The CLI boundary: a plan write failure is exit 1, not "Resolved".

        State commits before the plan update, so a swallowed save error leaves
        state.json fixed and plan.json still listing the id while the command
        reports success. The message must name the write, not the load.
        """
        import amussis.app.commands.resolve.living_plan as living_plan_mod
        from amussis.engine._plan.persistence import plan_path_for_state, save_plan
        from amussis.engine._plan.schema import empty_plan

        state_file = tmp_path / "state.json"
        plan_file = plan_path_for_state(state_file)
        plan = empty_plan()
        plan["queue_order"] = ["f1"]
        save_plan(plan, plan_file)

        state = {
            "issues": {"f1": {"status": "open"}},
            "overall_score": 60,
            "objective_score": 58,
            "strict_score": 50,
            "verified_strict_score": 49,
            "stats": {},
            "scan_count": 1,
            "last_scan": "2025-01-01",
        }
        monkeypatch.setattr(resolve_mod, "state_path", lambda _args: state_file)
        monkeypatch.setattr(
            resolve_mod, "require_triage_current_or_exit", lambda **_k: None
        )
        _patch_locked_state(monkeypatch, state)
        monkeypatch.setattr(
            state_mod,
            "resolve_issues",
            lambda state, pattern, status, note, **kwargs: ["f1"],
        )
        monkeypatch.setattr(
            living_plan_mod,
            "save_plan",
            lambda *_a, **_k: (_ for _ in ()).throw(
                OSError(28, "No space left on device")
            ),
        )

        class FakeArgs:
            status = "fixed"
            note = "Refactored the module to use proper dependency injection patterns"
            attest = "I have actually fixed this and I am not gaming the score."
            patterns = ["f1"]
            lang = None
            path = "."
            force_resolve = False

        with pytest.raises(CommandError) as exc_info:
            cmd_resolve(FakeArgs())
        assert exc_info.value.exit_code == 1
        assert "could not save plan" in exc_info.value.message
        assert str(plan_file) in exc_info.value.message
        assert "Resolved" not in capsys.readouterr().out


class TestCmdSuppress:
    def test_attestation_requires_substantive_statement(self):
        """Phrase matching was theater: any operator shown the error could
        echo 'not gaming' back. The gate requires a substantive statement
        (>= 10 trimmed chars, rejecting unedited placeholders) while still
        accepting legacy phrasing."""
        assert not validate_attestation(None)
        assert not validate_attestation("")
        assert not validate_attestation("   ")
        assert not validate_attestation("fixed it")
        assert not validate_attestation("...")
        assert not validate_attestation("<reason>")
        assert not validate_attestation("<why>")
        assert not validate_attestation("TBD")
        assert validate_attestation("reviewed the suppress decision")
        assert validate_attestation(
            "I have actually reviewed this finding and I am not gaming the score."
        )

    def test_suppress_without_attestation_exits(self, monkeypatch, capsys):
        monkeypatch.setattr(resolve_mod, "state_path", lambda a: "/tmp/fake.json")

        class FakeArgs:
            pattern = "unused::*"
            attest = None
            _config = {}
            lang = None
            path = "."

        with pytest.raises(CommandError) as exc_info:
            cmd_suppress(FakeArgs())
        assert exc_info.value.exit_code == 2
        err = capsys.readouterr().err
        assert "Suppress requires a non-empty --attest" in err

    def test_suppress_save_state_error_exits(self, monkeypatch, capsys, tmp_path):
        from amussis.app.commands.helpers.command_runtime import CommandRuntime

        fake_state = {"issues": {}}
        state_file = tmp_path / "state.json"
        state_file.write_text("{}", encoding="utf-8")
        fake_runtime = CommandRuntime(
            config={},
            state=fake_state,
            state_path=state_file,
        )
        monkeypatch.setattr(
            state_persistence_mod,
            "mutate_state",
            lambda fn, sp, **_kwargs: (_ for _ in ()).throw(OSError("readonly")),
        )
        monkeypatch.setattr(state_mod, "remove_ignored_issues", lambda state, pattern: 0)
        monkeypatch.setattr(
            suppress_mod, "save_config_or_exit", lambda _config: None
        )
        monkeypatch.setattr(suppress_mod, "resolve_lang", lambda args: None)

        class FakeArgs:
            pattern = "unused::*"
            attest = "I have actually reviewed this and I am not gaming the score."
            _config = {}
            lang = None
            path = "."
            runtime = fake_runtime

        with pytest.raises(CommandError) as exc_info:
            cmd_suppress(FakeArgs())
        assert exc_info.value.exit_code == 1
        assert "could not save state" in exc_info.value.message

    def test_suppress_accepts_reviewed_style_attestation(
        self, suppress_success_stubs
    ):
        from amussis.app.commands.helpers.command_runtime import CommandRuntime

        fake_runtime = CommandRuntime(
            config={},
            state={"issues": {}, "last_scan": "2026-05-13T00:00:00+00:00"},
            state_path=Path("/tmp/fake.json"),
        )

        class FakeArgs:
            pattern = "unused::*"
            attest = "I reviewed this suppress decision and I am not gaming the score."
            _config = {}
            lang = None
            path = "."
            runtime = fake_runtime

        assert cmd_suppress(FakeArgs()) is None


class TestResolveHelperModules:
    def test_command_runtime_prefers_explicit_runtime(self) -> None:
        runtime = command_runtime_mod.CommandRuntime(
            config={"strict_target": 95},
            state={"issues": {}},
            state_path=Path("/tmp/amussis-state.json"),
        )

        loaded = command_runtime_mod.command_runtime(argparse.Namespace(runtime=runtime))

        assert loaded is runtime
        assert loaded.config["strict_target"] == 95
        assert loaded.state == {"issues": {}}
        assert loaded.state_path == Path("/tmp/amussis-state.json")

    def test_command_runtime_builds_runtime_from_config_and_state(self, monkeypatch) -> None:
        fake_state = {"issues": {"one": {"status": "open"}}}
        captured: dict[str, object] = {}

        def _fake_load_state(path: Path) -> dict[str, object]:
            captured["state_path"] = path
            return fake_state

        monkeypatch.setattr(
            command_runtime_mod, "load_config", lambda strip_config_fn=None: {"badge": True}
        )
        monkeypatch.setattr(command_runtime_mod, "state_path", lambda _args: Path("var/amussis.json"))
        monkeypatch.setattr(command_runtime_mod, "load_state", _fake_load_state)

        runtime = command_runtime_mod.command_runtime(argparse.Namespace())

        assert runtime.config == {"badge": True}
        assert runtime.state == fake_state
        assert runtime.state_path == Path("var/amussis.json")
        assert captured["state_path"] == Path("var/amussis.json")

    def test_state_persistence_helpers_delegate_and_wrap_os_errors(self, monkeypatch) -> None:
        saved: dict[str, object] = {}

        def fake_mutate_state(fn, state_file, **_kwargs):
            state = {"issues": {}}
            result = fn(state)
            saved.update(state=state, state_file=state_file)
            return result

        monkeypatch.setattr(state_persistence_mod, "mutate_state", fake_mutate_state)
        monkeypatch.setattr(
            state_persistence_mod.config_mod,
            "save_config",
            lambda config: saved.update(config=config),
        )

        state_file = Path("/tmp/amussis-state.json")
        config = {"strict_target": 95}

        marker = object()
        assert state_persistence_mod.mutate_state_or_exit(lambda _state: marker, state_file) is marker
        state_persistence_mod.save_config_or_exit(config)

        assert saved["state"] == {"issues": {}}
        assert saved["state_file"] == state_file
        assert saved["config"] is config

        monkeypatch.setattr(
            state_persistence_mod,
            "mutate_state",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("readonly")),
        )
        monkeypatch.setattr(
            state_persistence_mod.config_mod,
            "save_config",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("disk full")),
        )

        with pytest.raises(CommandError, match="could not save state: readonly"):
            state_persistence_mod.mutate_state_or_exit(lambda _state: None, state_file)
        with pytest.raises(CommandError, match="could not save config: disk full"):
            state_persistence_mod.save_config_or_exit(config)

def test_print_next_command_tail_names_pending_triage(capsys) -> None:
    """Resolve tail must name pending triage instead of a bare Next command."""
    from amussis.app.commands.resolve.render import _print_next_command
    from amussis.engine._plan.schema import empty_plan

    plan = empty_plan()
    plan["plan_start_scores"] = {"strict": 72.0}
    plan["epic_triage_meta"] = {"triaged_ids": ["review::old"]}
    state = {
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
            },
            "review::new": {
                "id": "review::new",
                "status": "open",
                "detector": "review",
                "summary": "New review issue",
            },
        }
    }

    next_command = _print_next_command(state, plan)

    out = capsys.readouterr().out
    assert next_command == "amussis next"
    assert (
        "Phase: execute \u00b7 triage: pending behind objective backlog "
        "(1 new review item) \u2014 amussis plan triage" in out
    )
    assert out.index("triage: pending") < out.index("Next command:")
