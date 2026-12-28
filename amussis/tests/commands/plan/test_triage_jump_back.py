"""Tests for jump-back: re-running earlier triage stages."""

from __future__ import annotations

import pytest

import amussis.app.commands.plan.triage.cmd as triage_mod
from amussis.base.exception_sets import TriageValidationError
from amussis.tests.commands.plan._triage_test_helpers import (
    COMPLETE_STRATEGY,
    FIVE_ISSUE_VERDICT_REPORT,
    enriched_jump_back_plan as _plan_with_enriched_clusters,
    fake_args as _fake_args,
    jump_back_plan_with_stages as _plan_with_stages,
    patch_triage as _patch_triage,
    state_with_issues as _state_with_issues,
)


class TestJumpBackReflect:
    def test_rerun_reflect_with_new_report_clears_organize_confirmation(self, monkeypatch, capsys):
        """Re-running reflect with --report clears organize's confirmed_at."""
        plan = _plan_with_enriched_clusters(
            ["observe", "reflect", "organize"], confirmed=True,
        )
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")

        _patch_triage(monkeypatch, plan, state)

        new_report = (
            "Revised strategy for r1 r2 r3 r4 r5: after further analysis, the naming issues "
            "have a deeper root cause than initially thought. Need to "
            "restructure approach to address the root cause first."
        )
        args = _fake_args(stage="reflect", report=new_report)
        triage_mod.cmd_plan_triage(args)

        stages = plan["epic_triage_meta"]["triage_stages"]
        assert stages["reflect"]["report"] == new_report
        assert stages["reflect"].get("confirmed_at") is None
        assert stages["organize"].get("confirmed_at") is None

    def test_rerun_reflect_without_report_reuses_data(self, monkeypatch, capsys):
        """Re-running reflect without --report reuses existing report."""
        plan = _plan_with_stages("observe", "reflect", confirmed=True)
        original_report = plan["epic_triage_meta"]["triage_stages"]["reflect"]["report"]
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")

        _patch_triage(monkeypatch, plan, state)

        args = _fake_args(stage="reflect")
        triage_mod.cmd_plan_triage(args)

        stages = plan["epic_triage_meta"]["triage_stages"]
        assert stages["reflect"]["report"] == original_report
        out = capsys.readouterr().out
        assert "preserved" in out.lower()

    def test_rerun_reflect_without_report_preserves_own_confirmation(self, monkeypatch, capsys):
        """Reuse mode preserves reflect's own confirmed_at (data unchanged)."""
        plan = _plan_with_stages("observe", "reflect", confirmed=True)
        original_confirmed = plan["epic_triage_meta"]["triage_stages"]["reflect"]["confirmed_at"]
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")

        _patch_triage(monkeypatch, plan, state)

        args = _fake_args(stage="reflect")
        triage_mod.cmd_plan_triage(args)

        stages = plan["epic_triage_meta"]["triage_stages"]
        assert stages["reflect"].get("confirmed_at") == original_confirmed


class TestJumpBackObserve:
    def test_rerun_observe_cascades_to_reflect_and_organize(self, monkeypatch, capsys):
        """Jumping back to observe with new report clears reflect + organize confirmations."""
        plan = _plan_with_enriched_clusters(
            ["observe", "reflect", "organize"], confirmed=True,
        )
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")

        _patch_triage(monkeypatch, plan, state)

        new_report = FIVE_ISSUE_VERDICT_REPORT
        args = _fake_args(stage="observe", report=new_report)
        triage_mod.cmd_plan_triage(args)

        stages = plan["epic_triage_meta"]["triage_stages"]
        assert stages["observe"]["report"] == new_report
        assert stages["observe"].get("confirmed_at") is None
        assert stages["reflect"].get("confirmed_at") is None
        assert stages["organize"].get("confirmed_at") is None


class TestJumpBackThenFoldConfirm:
    def test_jump_back_then_fold_confirm_forward(self, monkeypatch, capsys):
        """Jump back to reflect (reuse), then --stage organize with --attestation fold-confirms."""
        plan = _plan_with_enriched_clusters(
            ["observe", "reflect", "organize"], confirmed=True,
        )
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")

        _patch_triage(monkeypatch, plan, state)

        args = _fake_args(stage="reflect")
        triage_mod.cmd_plan_triage(args)

        stages = plan["epic_triage_meta"]["triage_stages"]
        assert stages["reflect"].get("confirmed_at") is not None
        assert stages["organize"].get("confirmed_at") is None

        organize_report = (
            "Re-organized after reviewing. The fix-naming cluster structure "
            "is still valid. Priority ordering unchanged. This cluster "
            "addresses the root cause of naming inconsistencies."
        )
        attestation = (
            "I have reviewed the fix-naming cluster and the reflect strategy "
            "remains valid — the naming dimension analysis is correct"
        )
        args2 = _fake_args(
            stage="organize",
            report=organize_report,
            attestation=attestation,
        )
        triage_mod.cmd_plan_triage(args2)

        stages = plan["epic_triage_meta"]["triage_stages"]
        assert "organize" in stages
        assert stages["organize"]["report"] == organize_report


class TestCompleteJumpBackGuidance:
    def test_complete_shows_jump_back_guidance(self, monkeypatch, capsys):
        """The --complete summary includes guidance on revising earlier stages."""
        plan = _plan_with_enriched_clusters(
            ["observe", "reflect", "organize", "enrich", "sense-check"], confirmed=True,
        )
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")

        _patch_triage(monkeypatch, plan, state)

        args = _fake_args(complete=True, strategy=COMPLETE_STRATEGY)
        triage_mod.cmd_plan_triage(args)

        out = capsys.readouterr().out
        assert "revise" in out.lower()
        assert "--stage" in out


class TestRerunWithoutPriorData:
    def test_rerun_stage_without_prior_data_still_requires_report(self, monkeypatch, capsys):
        """When stage has no existing data and no --report, error as before."""
        plan = _plan_with_stages("observe", confirmed=True)
        state = _state_with_issues("r1", "r2", "r3")

        _patch_triage(monkeypatch, plan, state)

        args = _fake_args(stage="reflect")
        with pytest.raises(TriageValidationError) as excinfo:
            triage_mod.cmd_plan_triage(args)

        assert excinfo.value.exit_code == 2
        assert "--report is required" in str(excinfo.value)
        assert "--report is required" not in capsys.readouterr().out
        stages = plan["epic_triage_meta"]["triage_stages"]
        assert "reflect" not in stages


class TestStageProgressShowsNeedsConfirm:
    def test_stage_progress_shows_needs_confirm(self, monkeypatch, capsys):
        """After cascade-clear, stage progress shows 'needs confirm' for unconfirmed stages."""
        plan = _plan_with_enriched_clusters(
            ["observe", "reflect", "organize"], confirmed=True,
        )
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")

        _patch_triage(monkeypatch, plan, state)

        new_report = (
            "Revised strategy for r1 r2 r3 r4 r5: after further analysis, the naming issues "
            "have a deeper root cause than initially thought. Need to "
            "restructure approach to address the root cause first."
        )
        args = _fake_args(stage="reflect", report=new_report)
        triage_mod.cmd_plan_triage(args)
        capsys.readouterr()

        args2 = _fake_args()
        triage_mod.cmd_plan_triage(args2)
        out = capsys.readouterr().out

        assert "needs confirm" in out
