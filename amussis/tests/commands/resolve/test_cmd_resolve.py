"""Tests for amussis.app.commands.resolve — resolve/ignore command logic."""

import argparse
import inspect
from pathlib import Path
from types import SimpleNamespace

import pytest

import amussis.app.commands.helpers.command_runtime as command_runtime_mod
import amussis.app.commands.resolve.cmd as resolve_mod
import amussis.app.commands.suppress as suppress_mod
import amussis.app.commands.helpers.state_persistence as state_persistence_mod
import amussis.engine.plan_state as plan_mod
import amussis.intelligence.narrative.core as narrative_mod
import amussis.state as state_mod
from amussis.app.commands.resolve.cmd import cmd_resolve
from amussis.app.commands.resolve.plan_load import (
    DegradedPlanWarningState,
    ResolvePlanAccess,
)
from amussis.app.commands.suppress import cmd_suppress
from amussis.app.commands.helpers.attestation import (
    JUDGMENT_ATTESTATION_ALTERNATIVES,
    JUDGMENT_ATTESTATION_PHRASES,
    _phrase_requirement_text,
    validate_attestation,
)
from amussis.base.exception_sets import CommandError, UsageError
from amussis.engine._work_queue.core import ATTEST_EXAMPLE


@pytest.fixture(autouse=True)
def _isolate_plan(monkeypatch):
    """Prevent resolve tests from touching the real .amussis/plan.json."""
    monkeypatch.setattr(plan_mod, "has_living_plan", lambda: False)


def _patch_locked_state(monkeypatch, state: dict) -> None:
    """Point the resolve write door at an in-memory document.

    ``cmd_resolve`` commits through ``mutate_state_or_exit``; the tests drive the
    real mutator against a fixture document instead of a state file.
    """
    monkeypatch.setattr(
        resolve_mod,
        "mutate_state_or_exit",
        lambda fn, _state_file: fn(state),
    )


# ---------------------------------------------------------------------------
# cmd_resolve with mocked state
# ---------------------------------------------------------------------------







# ---------------------------------------------------------------------------
# cmd_resolve with mocked state
# ---------------------------------------------------------------------------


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
        assert "Manual resolve requires --attest" in err
        assert "Required keywords: 'I have actually' and 'not gaming'." in err
        assert f'--attest "{ATTEST_EXAMPLE}"' in err

    def test_fixed_with_incomplete_attestation_exits(self, monkeypatch, capsys):
        monkeypatch.setattr(resolve_mod, "state_path", lambda a: "/tmp/fake.json")

        class FakeArgs:
            status = "fixed"
            note = "Refactored the module to use proper dependency injection patterns"
            attest = "I fixed this for real."
            patterns = ["test::a.ts::foo"]
            lang = None
            path = "."

        with pytest.raises(CommandError) as exc_info:
            cmd_resolve(FakeArgs())
        assert exc_info.value.exit_code == 2
        err = capsys.readouterr().err
        assert "missing required keyword(s)" in err
        assert "'i have actually'" in err
        assert "'not gaming'" in err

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

    def test_resolve_successful(self, monkeypatch, capsys):
        """Resolving issues should print a success message."""
        monkeypatch.setattr(resolve_mod, "state_path", lambda a: "/tmp/fake.json")
        monkeypatch.setattr(resolve_mod, "require_triage_current_or_exit", lambda **kwargs: None)
        monkeypatch.setattr(resolve_mod, "_write_resolve_query_entry", lambda _ctx: None)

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
            narrative_mod,
            "compute_narrative",
            lambda state, **kw: {"headline": "test", "milestone": None},
        )

        monkeypatch.setattr(resolve_mod, "resolve_lang", lambda args: None)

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
        from amussis.engine._state.filtering import make_issue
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
        monkeypatch.setattr(resolve_mod, "show_score_with_plan_context", lambda *_a: None)
        monkeypatch.setattr(resolve_mod, "render_commit_guidance", lambda *_a: None)
        monkeypatch.setattr(resolve_mod, "_print_subjective_reset_hint", lambda **_kw: None)
        monkeypatch.setattr(resolve_mod, "_print_next_command", lambda _state: "")
        monkeypatch.setattr(resolve_mod, "_write_resolve_query_entry", lambda _ctx: None)
        monkeypatch.setattr(resolve_mod, "print_fixed_next_user_message", lambda **_kw: None)
        monkeypatch.setattr(resolve_mod, "resolve_lang", lambda _args: None)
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
        from amussis.engine._state.filtering import make_issue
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

    def test_reopen_without_attestation_allowed(self, monkeypatch, capsys):
        monkeypatch.setattr(resolve_mod, "state_path", lambda a: "/tmp/fake.json")
        monkeypatch.setattr(resolve_mod, "_write_resolve_query_entry", lambda _ctx: None)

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
        monkeypatch.setattr(
            narrative_mod,
            "compute_narrative",
            lambda state, **kw: {"headline": "test", "milestone": None},
        )
        monkeypatch.setattr(resolve_mod, "resolve_lang", lambda args: None)

        class FakeArgs:
            status = "open"
            note = "reopened for follow-up"
            attest = None
            patterns = ["f1"]
            lang = None
            path = "."

        cmd_resolve(FakeArgs())
        out = capsys.readouterr().out
        assert "Reopened 1" in out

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
        # The real CLI boundary: a failing write surfaces as CommandError.
        monkeypatch.setattr(
            state_persistence_mod,
            "mutate_state",
            lambda fn, sp: (_ for _ in ()).throw(OSError("disk full")),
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
        """
        from amussis.app.commands.resolve.plan_load import (
            DegradedPlanWarningState,
            ResolvePlanAccess,
        )
        from amussis.base.exception_sets import PlanGateBlockedError
        from amussis.engine._state.filtering import make_issue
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
        monkeypatch.setattr(
            resolve_mod,
            "load_resolve_plan_access",
            lambda: ResolvePlanAccess(
                plan={
                    "queue_order": [protected["id"], other["id"]],
                    "epic_triage_meta": {
                        "protected_review_issue_ids": [protected["id"]]
                    },
                },
                degraded=False,
                error_kind=None,
                warning_state=DegradedPlanWarningState(),
            ),
        )

        class FakeArgs:
            status = "fixed"
            note = "Refactored the module to use proper dependency injection patterns"
            attest = "I have actually fixed this and I am not gaming the score."
            patterns = [protected["id"], other["id"]]
            lang = None
            path = "."
            force_resolve = False

        with pytest.raises(PlanGateBlockedError) as exc_info:
            cmd_resolve(FakeArgs())
        assert exc_info.value.exit_code == 3
        assert protected["id"] in str(exc_info.value)
        # All-or-nothing: the unprotected sibling must not be resolved either.
        assert state["work_items"][protected["id"]]["status"] == "open"
        assert state["work_items"][other["id"]]["status"] == "open"

    def test_resolve_reports_zero_match_patterns_and_still_exits_zero(
        self, monkeypatch, capsys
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
        from amussis.engine._state.filtering import make_issue
        from amussis.engine._state.schema import empty_state

        state = empty_state()
        issue = make_issue(
            "unused", "src/open.py", "open", tier=2,
            confidence="high", summary="open issue",
        )
        state["work_items"] = {issue["id"]: issue}

        monkeypatch.setattr(resolve_mod, "state_path", lambda _args: "/tmp/fake.json")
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
        monkeypatch.setattr(resolve_mod, "show_score_with_plan_context", lambda *_a: None)
        monkeypatch.setattr(resolve_mod, "render_commit_guidance", lambda *_a: None)
        monkeypatch.setattr(resolve_mod, "_print_subjective_reset_hint", lambda **_kw: None)
        monkeypatch.setattr(resolve_mod, "_print_next_command", lambda _state: "")
        monkeypatch.setattr(resolve_mod, "_write_resolve_query_entry", lambda _ctx: None)
        monkeypatch.setattr(resolve_mod, "print_fixed_next_user_message", lambda **_kw: None)
        monkeypatch.setattr(resolve_mod, "resolve_lang", lambda _args: None)
        monkeypatch.setattr(
            narrative_mod,
            "compute_narrative",
            lambda *_a, **_kw: {"milestone": None},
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
        self, monkeypatch, capsys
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
        from amussis.engine._state.filtering import make_issue
        from amussis.engine._state.schema import empty_state

        state = empty_state()
        issue = make_issue(
            "smells", "src/a.py", "x", tier=2,
            confidence="high", summary="x",
        )
        state["work_items"] = {issue["id"]: issue}

        monkeypatch.setattr(resolve_mod, "state_path", lambda _args: "/tmp/fake.json")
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
        monkeypatch.setattr(resolve_mod, "show_score_with_plan_context", lambda *_a: None)
        monkeypatch.setattr(resolve_mod, "render_commit_guidance", lambda *_a: None)
        monkeypatch.setattr(resolve_mod, "_print_subjective_reset_hint", lambda **_kw: None)
        monkeypatch.setattr(resolve_mod, "_print_next_command", lambda _state: "")
        monkeypatch.setattr(resolve_mod, "_write_resolve_query_entry", lambda _ctx: None)
        monkeypatch.setattr(resolve_mod, "print_fixed_next_user_message", lambda **_kw: None)
        monkeypatch.setattr(resolve_mod, "resolve_lang", lambda _args: None)
        monkeypatch.setattr(
            narrative_mod,
            "compute_narrative",
            lambda *_a, **_kw: {"milestone": None},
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
        # Only the write is faulted: load and has_living_plan stay real, so the
        # test also pins that the plan path the command derives is the one it
        # tries to save.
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
    def test_attest_requirement_sentence_has_no_top_level_disjunction(self):
        """Every " or " in the rendered rule must sit inside parentheses.

        The renderer used to join a required phrase and an alternative group with
        a bare " and ", producing "'not gaming' and 'i have actually' or
        'reviewed'".  Read the way a reader reads it, that is
        ('not gaming' AND 'i have actually') OR 'reviewed' -- so --attest
        "reviewed" looks sufficient and the gate refuses it.  The renderer's own
        docstring claimed the text can never ask for something the gate rejects;
        this pin is what makes the claim checkable.
        """
        cases = [
            (JUDGMENT_ATTESTATION_PHRASES, JUDGMENT_ATTESTATION_ALTERNATIVES),
            (("i have actually", "not gaming"), None),
            (("a", "b"), (("c", "d"), ("e", "f"))),
            (("only",), None),
        ]
        for required, groups in cases:
            sentence = _phrase_requirement_text(required, groups)
            depth = 0
            for i, char in enumerate(sentence):
                if char == "(":
                    depth += 1
                elif char == ")":
                    depth -= 1
                    assert depth >= 0, f"unbalanced: {sentence!r}"
                elif sentence.startswith(" or ", i):
                    assert depth > 0, f"top-level disjunction: {sentence!r}"
            assert depth == 0, f"unclosed group: {sentence!r}"

        # The concrete harm the shape prevents: a lone alternative is refused.
        assert not validate_attestation(
            "reviewed",
            required_phrases=JUDGMENT_ATTESTATION_PHRASES,
            any_of_phrases=JUDGMENT_ATTESTATION_ALTERNATIVES,
        )
        # And the sentence's own recipe passes, for both alternative members.
        for phrase in ("i have actually", "reviewed"):
            assert validate_attestation(
                f"not gaming {phrase}",
                required_phrases=JUDGMENT_ATTESTATION_PHRASES,
                any_of_phrases=JUDGMENT_ATTESTATION_ALTERNATIVES,
            )

    def test_attestation_gate_refuses_a_statement_that_denies_the_act(self):
        """Bare substring matching used to score a denial as its keyword.

        ``unreviewed`` contains ``reviewed``; "not reviewed" contains
        ``reviewed``; "i have actually reviewed nothing" contains "i have
        actually". Each of those passed the gate and would be written to
        the audit log as if the operator had attested the opposite. The
        match is now word-bounded and a match is void inside a small
        negation window on either side.
        """
        denied = [
            "this is unreviewed and not gaming",
            "i have not reviewed it, not gaming",
            "never actually reviewed, not gaming",
            "i have actually reviewed nothing, not gaming",
            "without actually reviewing, not gaming",
        ]
        for attestation in denied:
            assert not validate_attestation(
                attestation,
                required_phrases=JUDGMENT_ATTESTATION_PHRASES,
                any_of_phrases=JUDGMENT_ATTESTATION_ALTERNATIVES,
            ), f"denial satisfied the gate: {attestation!r}"

        # The negation window must not over-fire: an honest attestation that
        # mentions the keyword near a negator of something else still passes.
        honest = [
            "i have actually reviewed this and it is not gaming the score",
            "not gaming: i have actually reviewed every flagged file",
            "i have actually reviewed the diff, not just skimmed it, and this is not gaming",
        ]
        for attestation in honest:
            assert validate_attestation(
                attestation,
                required_phrases=JUDGMENT_ATTESTATION_PHRASES,
                any_of_phrases=JUDGMENT_ATTESTATION_ALTERNATIVES,
            ), f"honest attestation refused: {attestation!r}"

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
        assert "Suppress requires --attest" in err
        # Derived from the renderer, not pasted: the sentence used to read
        # "'not gaming' and 'i have actually' or 'reviewed'", which parses as
        # ('not gaming' AND 'i have actually') OR 'reviewed' and so invited
        # --attest "reviewed" -- a phrase the gate refuses.
        assert (
            f"Required keywords: {_phrase_requirement_text(JUDGMENT_ATTESTATION_PHRASES, JUDGMENT_ATTESTATION_ALTERNATIVES)}."
            in err
        )
        assert f'--attest "{ATTEST_EXAMPLE}"' in err

    def test_suppress_save_state_error_exits(self, monkeypatch, capsys, tmp_path):
        from amussis.app.commands.helpers.command_runtime import CommandRuntime

        fake_state = {"issues": {}}
        # The save arm only runs for a document that exists: `suppress` never
        # manufactures one (a missing state file is answered by the canonical
        # recorder's stderr notice instead — see
        # tests/security/test_attestation_audit_trail.py). So the fixture
        # provides a real file for the injected OSError to meet.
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
            lambda fn, sp: (_ for _ in ()).throw(OSError("readonly")),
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

    def test_suppress_accepts_reviewed_style_attestation(self, monkeypatch):
        from amussis.app.commands.helpers.command_runtime import CommandRuntime

        fake_runtime = CommandRuntime(
            config={},
            state={"issues": {}, "last_scan": "2026-05-13T00:00:00+00:00"},
            state_path=Path("/tmp/fake.json"),
        )
        monkeypatch.setattr(state_mod, "remove_ignored_issues", lambda state, pattern: 0)
        monkeypatch.setattr(suppress_mod, "save_config_or_exit", lambda _config: None)
        monkeypatch.setattr(suppress_mod, "mutate_state_or_exit", lambda _fn, _state_file: (None, 0, {}))
        monkeypatch.setattr(suppress_mod, "show_score_with_plan_context", lambda *_a, **_k: None)
        monkeypatch.setattr(suppress_mod, "check_config_staleness", lambda _config: None)
        monkeypatch.setattr(suppress_mod, "resolve_lang", lambda args: None)
        monkeypatch.setattr(suppress_mod.narrative_mod, "compute_narrative", lambda *_a, **_k: {})
        monkeypatch.setattr(suppress_mod, "write_query", lambda _payload: None)

        class FakeArgs:
            pattern = "unused::*"
            attest = "I reviewed this suppress decision and I am not gaming the score."
            _config = {}
            lang = None
            path = "."
            runtime = fake_runtime

        cmd_suppress(FakeArgs())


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

        monkeypatch.setattr(command_runtime_mod, "load_config", lambda: {"badge": True})
        monkeypatch.setattr(command_runtime_mod, "state_path", lambda _args: "var/amussis.json")
        monkeypatch.setattr(command_runtime_mod, "load_state", _fake_load_state)

        runtime = command_runtime_mod.command_runtime(argparse.Namespace())

        assert runtime.config == {"badge": True}
        assert runtime.state == fake_state
        assert runtime.state_path == Path("var/amussis.json")
        assert captured["state_path"] == Path("var/amussis.json")

    def test_state_persistence_helpers_delegate_and_wrap_os_errors(self, monkeypatch) -> None:
        saved: dict[str, object] = {}

        def fake_mutate_state(fn, state_file):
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
            lambda *_args: (_ for _ in ()).throw(OSError("readonly")),
        )
        monkeypatch.setattr(
            state_persistence_mod.config_mod,
            "save_config",
            lambda *_args: (_ for _ in ()).throw(OSError("disk full")),
        )

        with pytest.raises(CommandError, match="could not save state: readonly"):
            state_persistence_mod.mutate_state_or_exit(lambda _state: None, state_file)
        with pytest.raises(CommandError, match="could not save config: disk full"):
            state_persistence_mod.save_config_or_exit(config)
