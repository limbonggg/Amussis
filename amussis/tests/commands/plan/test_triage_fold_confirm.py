"""Tests for fold-confirm shortcut in triage stages."""

from __future__ import annotations

import argparse
import io
import sys

import pytest

import amussis.app.commands.plan.triage.command as triage_mod
import amussis.app.commands.plan.triage.stages.completion as completion_mod
from amussis.app.commands.plan.triage.services import TriageServices
from amussis.base.exception_sets import (
    EXIT_BLOCKED,
    EXIT_USAGE,
    PlanGateBlockedError,
    TriageValidationError,
)
from amussis.engine._plan.schema import empty_plan
from amussis.engine._plan.constants import TRIAGE_STAGE_IDS
from amussis.engine._plan.triage.validation.completion_decisions import (
    evaluate_completion_readiness,
)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _state_with_issues(*ids: str, dimension: str = "naming") -> dict:
    issues = {}
    for fid in ids:
        issues[fid] = {
            "status": "open",
            "detector": "review",
            "file": "test.py",
            "summary": f"Review issue {fid}",
            "confidence": "medium",
            "tier": 2,
            "detail": {"dimension": dimension},
        }
    return {"issues": issues, "scan_count": 5, "dimension_scores": {}}


def _plan_with_stages(*stage_names: str, confirmed: bool = False) -> dict:
    plan = empty_plan()
    plan["queue_order"] = list(TRIAGE_STAGE_IDS)
    meta = plan.setdefault("epic_triage_meta", {})
    stages = meta.setdefault("triage_stages", {})
    for name in stage_names:
        stages[name] = {
            "stage": name,
            "report": (
                "A sufficiently long report for the stage that meets minimum "
                "length requirements and more text to ensure validation passes"
                " — covers r1 r2 r3 r4 r5"
            ),
            "cited_ids": ["r1", "r2", "r3"],
            "timestamp": "2025-06-01T00:00:00Z",
            "issue_count": 5,
        }
        if confirmed:
            stages[name]["confirmed_at"] = "2025-06-01T00:01:00Z"
            stages[name]["confirmed_text"] = (
                "I have thoroughly reviewed all the issues in naming dimension "
                "and this stage analysis is complete"
            )
    return plan


def _plan_with_enriched_clusters(stage_names, confirmed=False):
    """Plan with stages + enriched manual clusters (for organize tests)."""
    plan = _plan_with_stages(*stage_names, confirmed=confirmed)
    plan["clusters"]["fix-naming"] = {
        "name": "fix-naming",
        "issue_ids": ["r1", "r2", "r3", "r4", "r5"],
        "description": "Fix naming issues",
        "action_steps": ["step 1", "step 2", "step 3", "step 4", "step 5"],
        "auto": False,
        "user_modified": True,
        "created_at": "2025-06-01T00:00:00Z",
        "updated_at": "2025-06-01T00:00:00Z",
        "cluster_key": "",
        "action": None,
    }
    return plan


def _fake_runtime(state: dict):
    return type("Ctx", (), {"state": state, "config": {}})()


def _fake_args(**overrides) -> argparse.Namespace:
    defaults = {
        "lang": None,
        "path": ".",
        "confirm": None,
        "attestation": None,
        "confirmed": None,
        "stage": None,
        "report": None,
        "complete": False,
        "confirm_existing": False,
        "strategy": None,
        "note": None,
        "start": False,
        "dry_run": False,
    }
    defaults.update(overrides)
    return argparse.Namespace(**defaults)


def _fake_services(plan, state, save_plan_fn=None):
    """Build a fake TriageServices with test stubs."""
    return TriageServices(
        command_runtime=lambda args: _fake_runtime(state),
        load_plan=lambda *a, **kw: plan,
        save_plan=save_plan_fn or (lambda p, *a, **kw: None),
        collect_triage_input=lambda p, s: type("TI", (), {
            "open_issues": s.get("issues", {}),
            "resolved_issues": {},
            "new_since_last": [],
            "resolved_since_last": [],
            "existing_clusters": {},
        })(),
        detect_recurring_patterns=lambda _a, _b: {},
        append_log_entry=lambda *a, **kw: None,
        extract_issue_citations=lambda text, ids: set(),
        build_triage_prompt=lambda si: "prompt",
    )


def _patch_triage(monkeypatch, plan, state, save_plan_fn=None):
    """Apply standard triage monkeypatches."""
    monkeypatch.setattr(
        triage_mod, "default_triage_services",
        lambda: _fake_services(plan, state, save_plan_fn),
    )
    monkeypatch.setattr(triage_mod, "require_issue_inventory", lambda s: True)


# ---------------------------------------------------------------------------
# Tests: reflect auto-confirms observe
# ---------------------------------------------------------------------------

class TestReflectFoldConfirmObserve:
    def test_reflect_auto_confirms_observe_with_attestation(self, monkeypatch, capsys):
        """When observe is unconfirmed, --stage reflect with --attestation auto-confirms observe."""
        plan = _plan_with_stages("observe", confirmed=False)
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")

        _patch_triage(monkeypatch, plan, state)

        attestation = (
            "I have thoroughly reviewed all the naming dimension issues "
            "and the observation analysis is correct and complete"
        )
        reflect_report = (
            "No recurring patterns detected for r1 r2 r3 r4 r5. This is a first triage so "
            "the strategy is to address naming issues first. No prior completed "
            "work to compare against."
        )
        args = _fake_args(
            stage="reflect",
            report=reflect_report,
            attestation=attestation,
        )
        triage_mod.cmd_plan_triage(args)

        stages = plan["epic_triage_meta"]["triage_stages"]
        # Observe should now be confirmed
        assert stages["observe"].get("confirmed_at") is not None
        # Reflect should be recorded
        assert "reflect" in stages

        out = capsys.readouterr().out
        assert "auto-confirmed" in out.lower()

    def test_reflect_blocks_without_attestation_when_observe_unconfirmed(self, monkeypatch, capsys):
        """Without --attestation, reflect is blocked when observe isn't confirmed."""
        plan = _plan_with_stages("observe", confirmed=False)
        state = _state_with_issues("r1", "r2", "r3")

        _patch_triage(monkeypatch, plan, state)

        reflect_report = (
            "Strategy analysis of current issues with enough length to pass validation."
        )
        args = _fake_args(stage="reflect", report=reflect_report)
        with pytest.raises(PlanGateBlockedError) as excinfo:
            triage_mod.cmd_plan_triage(args)

        err = capsys.readouterr()
        # An unconfirmed predecessor is a workflow gate: exit 3, with the reason
        # and the remediation hints on the exception and none of it on stdout.
        assert excinfo.value.exit_code == EXIT_BLOCKED
        assert "Cannot reflect" in str(excinfo.value)
        assert "not confirmed" in str(excinfo.value).lower()
        assert "attestation" in str(excinfo.value).lower()
        assert "Cannot reflect" not in err.out
        assert "not confirmed" not in err.out.lower()
        # Reflect should NOT be recorded
        stages = plan["epic_triage_meta"]["triage_stages"]
        assert "reflect" not in stages

    def test_reflect_attestation_must_reference_dimension(self, monkeypatch, capsys):
        """Attestation must mention at least one dimension from the observe summary."""
        plan = _plan_with_stages("observe", confirmed=False)
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")

        _patch_triage(monkeypatch, plan, state)

        # Attestation that does NOT reference any dimension
        attestation = (
            "I have thoroughly reviewed the analysis and it appears to be "
            "complete and correct and covers all aspects adequately"
        )
        reflect_report = (
            "No recurring patterns detected. Strategy is to address all issues. "
            "No prior completed work to compare against."
        )
        args = _fake_args(
            stage="reflect",
            report=reflect_report,
            attestation=attestation,
        )
        with pytest.raises(TriageValidationError) as excinfo:
            triage_mod.cmd_plan_triage(args)

        # The attestation TEXT is this command's own argument — rewrite it and
        # the same command succeeds — so the content check refuses with exit 2
        # on the exception, naming the dimension the caller must mention.
        assert excinfo.value.exit_code == EXIT_USAGE
        assert "must reference at least one dimension" in str(excinfo.value)
        assert "naming" in str(excinfo.value)
        assert "must reference at least one dimension" not in capsys.readouterr().out
        # Observe should NOT be confirmed (bad attestation)
        stages = plan["epic_triage_meta"]["triage_stages"]
        assert stages["observe"].get("confirmed_at") is None


# ---------------------------------------------------------------------------
# Tests: organize auto-confirms reflect
# ---------------------------------------------------------------------------

class TestOrganizeFoldConfirmReflect:
    def test_organize_auto_confirms_reflect_with_attestation(self, monkeypatch, capsys):
        """When reflect is unconfirmed, --stage organize with --attestation auto-confirms reflect.

        strategize is recorded and confirmed for real: the stage view no
        longer synthesizes a phantom "legacy" strategize, so without it the
        progression stops at the first stage and organize is refused before
        the inline fold-confirm can run.
        """
        plan = _plan_with_enriched_clusters(
            ["strategize", "observe", "reflect"], confirmed=False,
        )
        # Manually confirm strategize and observe (needed for the
        # reflect->organize flow)
        stages = plan["epic_triage_meta"]["triage_stages"]
        stages["strategize"]["confirmed_at"] = "2025-06-01T00:00:00Z"
        stages["strategize"]["confirmed_text"] = "confirmed"
        stages["observe"]["confirmed_at"] = "2025-06-01T00:01:00Z"
        stages["observe"]["confirmed_text"] = "confirmed"

        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")

        _patch_triage(monkeypatch, plan, state)

        # Attestation references a cluster name
        attestation = (
            "I have thoroughly reviewed the strategy and the fix-naming cluster "
            "approach addresses the core naming dimension issues properly"
        )
        organize_report = (
            "Organized all issues r1 r2 r3 r4 r5 into fix-naming cluster. Priority is to "
            "address the naming conventions first as they affect readability. "
            "This is the primary focus and unblocks future work."
        )
        args = _fake_args(
            stage="organize",
            report=organize_report,
            attestation=attestation,
        )
        triage_mod.cmd_plan_triage(args)

        stages = plan["epic_triage_meta"]["triage_stages"]
        # Reflect should now be confirmed
        assert stages["reflect"].get("confirmed_at") is not None
        # Organize should be recorded
        assert "organize" in stages

        out = capsys.readouterr().out
        assert "auto-confirmed" in out.lower()


# ---------------------------------------------------------------------------
# Tests: complete auto-confirms organize
# ---------------------------------------------------------------------------

class TestCompleteFoldConfirmOrganize:
    def test_complete_auto_confirms_organize_with_attestation(self, monkeypatch, capsys):
        """When organize is unconfirmed, --complete with --attestation auto-confirms it.

        The fixture records all six stages: completion enforces the full
        six-stage gate (``require_confirmed_stages=True``), so a plan missing
        strategize — or any other stage — is refused before the inline
        auto-confirm can run. The assertion pins that completion ACTUALLY
        happened (the stage archive exists and carries the auto-confirmed
        organize), because ``"complete" in out`` also matches the refusal
        ``"Cannot complete: ..."`` and proved nothing.
        """
        plan = _plan_with_enriched_clusters(
            ["strategize", "observe", "reflect", "organize", "enrich", "sense-check"],
            confirmed=True,
        )
        stages = plan["epic_triage_meta"]["triage_stages"]
        # Only organize is left awaiting confirmation; that is what the
        # attestation must clear inline.
        stages["organize"].pop("confirmed_at")
        stages["organize"].pop("confirmed_text")

        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")

        _patch_triage(monkeypatch, plan, state)

        # Attestation references a cluster name
        attestation = (
            "I have thoroughly reviewed the prioritized plan and the fix-naming "
            "cluster is correctly organized with proper action steps"
        )
        strategy = (
            "Execute fix-naming cluster first to resolve all naming convention "
            "issues across the codebase. Start with the most impactful files "
            "and work outward. Verify each fix with a scan afterwards. "
            "The approach addresses root causes rather than symptoms. "
            "After naming is clean, move on to the next priority."
        )
        args = _fake_args(
            complete=True,
            strategy=strategy,
            attestation=attestation,
        )
        triage_mod.cmd_plan_triage(args)

        out = capsys.readouterr().out
        assert "auto-confirmed" in out.lower()
        # Completion really ran: the stages were archived into ``last_triage``
        # with organize carrying the attestation-derived confirmation.
        last = plan["epic_triage_meta"]["last_triage"]
        assert "organize" in last["stages"]
        assert last["stages"]["organize"]["confirmed_at"] is not None
        assert last["stages"]["organize"]["confirmed_text"] == attestation.strip()
        assert last["strategy"] == strategy
        assert plan["epic_triage_meta"]["triage_stages"] == {}


# ---------------------------------------------------------------------------
# Tests: existing confirm path still works
# ---------------------------------------------------------------------------

class TestExistingConfirmPathUnchanged:
    def test_existing_confirm_path_still_works(self, monkeypatch, capsys):
        """The explicit --confirm observe path still works as before."""
        plan = _plan_with_stages("observe", confirmed=False)
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")

        _patch_triage(monkeypatch, plan, state)

        attestation = (
            "I have thoroughly reviewed all the naming dimension issues "
            "and the observation analysis is correct and complete"
        )
        args = _fake_args(confirm="observe", attestation=attestation)
        triage_mod.cmd_plan_triage(args)

        stages = plan["epic_triage_meta"]["triage_stages"]
        assert stages["observe"].get("confirmed_at") is not None
        out = capsys.readouterr().out
        assert "confirmed" in out.lower()


# ---------------------------------------------------------------------------
# Tests: completion archives stages
# ---------------------------------------------------------------------------

class TestCompleteArchivesStages:
    def test_complete_archives_stages(self, monkeypatch, capsys):
        """After --complete, last_triage contains the stage data.

        All six stages are recorded and confirmed: completion enforces the
        full six-stage gate, so a fixture missing strategize never reaches
        the archival this test exercises.
        """
        plan = _plan_with_enriched_clusters(
            ["strategize", "observe", "reflect", "organize", "enrich", "sense-check"],
            confirmed=True,
        )
        # Add review issues to queue_order and cluster so coverage check works
        plan["queue_order"] = [*TRIAGE_STAGE_IDS, "review::test.py::r1", "review::test.py::r2"]
        plan["clusters"]["fix-naming"]["issue_ids"] = ["review::test.py::r1", "review::test.py::r2"]
        state = _state_with_issues("review::test.py::r1", "review::test.py::r2")

        _patch_triage(monkeypatch, plan, state)

        strategy = (
            "Execute fix-naming cluster first to resolve all naming convention "
            "issues across the codebase. Start with the most impactful files "
            "and work outward. Verify each fix with a scan afterwards. "
            "The approach addresses root causes rather than symptoms. "
            "After naming is clean, reassess remaining issues."
        )
        args = _fake_args(complete=True, strategy=strategy)
        triage_mod.cmd_plan_triage(args)

        meta = plan["epic_triage_meta"]
        assert "last_triage" in meta
        last = meta["last_triage"]
        assert "completed_at" in last
        assert "stages" in last
        assert "strategize" in last["stages"]
        assert "observe" in last["stages"]
        assert "reflect" in last["stages"]
        assert "organize" in last["stages"]
        assert last["strategy"] == strategy


_ALL_SIX = ("strategize", "observe", "reflect", "organize", "enrich", "sense-check")


def _six_stages(*, drop: str | None = None, unconfirm: str | None = None) -> dict:
    """All six stages recorded+confirmed, minus one deliberate defect."""
    stages: dict[str, dict] = {}
    for name in _ALL_SIX:
        if name == drop:
            continue
        record: dict = {"report": f"{name} report"}
        if name != unconfirm:
            record["confirmed_at"] = "2026-01-01T00:00:00Z"
            record["confirmed_text"] = "confirmed"
        stages[name] = record
    return stages


class TestCompletionStageGateDiscriminator:
    """The readiness verdict must tell callers WHICH gate refused.

    ``stage_gate_failed`` is what lets the manual ``--complete`` path raise a
    non-zero refusal for the six-stage gate while leaving the cluster gates on
    their existing guidance-emitting path.
    """

    @staticmethod
    def _readiness(stages: dict, state: dict):
        plan = {
            "epic_triage_meta": {"triage_stages": stages},
            "clusters": {},
        }
        return evaluate_completion_readiness(
            plan,
            state,
            require_confirmed_stages=True,
            emit=lambda _m: None,
        )

    def test_missing_strategize_is_a_stage_gate_failure(self) -> None:
        readiness = self._readiness(_six_stages(drop="strategize"), {"issues": {}})
        assert readiness.ok is False
        assert readiness.stage_gate_failed is True
        assert readiness.message == "Stage strategize not recorded."

    def test_unconfirmed_strategize_is_a_stage_gate_failure(self) -> None:
        readiness = self._readiness(
            _six_stages(unconfirm="strategize"), {"issues": {}}
        )
        assert readiness.ok is False
        assert readiness.stage_gate_failed is True
        assert readiness.message == "Stage strategize not confirmed."

    def test_all_six_confirmed_passes_the_stage_gate(self) -> None:
        readiness = self._readiness(_six_stages(), {"issues": {}})
        assert readiness.ok is True
        assert readiness.stage_gate_failed is False

    def test_a_cluster_refusal_is_not_a_stage_gate_failure(self) -> None:
        """Only the six-stage gate sets the discriminator.

        The cluster/disposition gates render their own guidance through
        ``emit``, so the manual path must keep routing them to recovery
        recording rather than raising a second, duplicating refusal.
        """
        stages = _six_stages()
        plan = {
            "epic_triage_meta": {"triage_stages": stages},
            "clusters": {
                "alpha": {
                    "issue_ids": ["r1"],
                    "description": "",
                    "action_steps": [],
                    "auto": False,
                }
            },
        }
        state = {
            "issues": {
                "r1": {
                    "status": "open",
                    "detector": "review",
                    "detail": {"dimension": "naming"},
                }
            }
        }
        readiness = evaluate_completion_readiness(
            plan,
            state,
            require_confirmed_stages=True,
            emit=lambda _m: None,
        )
        assert readiness.ok is False
        assert readiness.stage_gate_failed is False


class TestCompleteEnforcesSixStages:
    """``--complete`` is the one place the user SEES the six-stage result.

    It used to call ``evaluate_completion_readiness(require_confirmed_stages=
    False)`` — the only six-stage enforcement in the product, switched off
    exactly where it mattered, while the runner enforced the same plan with
    ``True``. A plan the runner rejected was finalized by hand. Now the manual
    path refuses with ``PlanGateBlockedError`` (``EXIT_BLOCKED`` = 3), the
    same non-zero contract as every other gate.
    """

    @staticmethod
    def _plan_with(defect: str) -> dict:
        plan = _plan_with_enriched_clusters(list(_ALL_SIX), confirmed=True)
        stages = plan["epic_triage_meta"]["triage_stages"]
        if defect == "missing":
            stages.pop("strategize")
        else:
            stages["strategize"].pop("confirmed_at")
            stages["strategize"].pop("confirmed_text")
        return plan

    _STRATEGY = (
        "Execute fix-naming cluster first to resolve all naming convention "
        "issues across the codebase. Start with the most impactful files and "
        "work outward. Verify each fix with a scan afterwards. The approach "
        "addresses root causes rather than symptoms. After naming is clean, "
        "move on to the next priority cluster and repeat."
    )

    def test_complete_refuses_unconfirmed_strategize_with_a_non_zero_gate(
        self, monkeypatch
    ) -> None:
        """Recorded-but-unconfirmed strategize reaches the readiness gate.

        Every stage is recorded, so the earlier organize/enrich/sense-check
        gates walk past all six and the six-stage confirmation gate is what
        refuses — with ``PlanGateBlockedError`` (``EXIT_BLOCKED`` = 3) on
        stderr, not a silent zero exit.
        """
        plan = self._plan_with("unconfirmed")
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")
        _patch_triage(monkeypatch, plan, state)
        args = _fake_args(complete=True, strategy=self._STRATEGY)

        with pytest.raises(PlanGateBlockedError) as excinfo:
            triage_mod.cmd_plan_triage(args)

        assert excinfo.value.default_exit_code == EXIT_BLOCKED
        assert "Stage strategize not confirmed." in str(excinfo.value)
        # Nothing was finalized.
        assert "last_triage" not in plan["epic_triage_meta"]

    def test_complete_refuses_a_missing_strategize_without_finalizing(
        self, monkeypatch, capsys
    ) -> None:
        """A missing strategize refuses through the raise channel and never finalizes.

        With strategize absent, the organize gate's
        ``_first_missing_recorded_stage`` catches it before the readiness gate
        runs. That gate lives in ``completion.py``, which this slice owns, and
        PL-E converted it to ``refuse_blocked`` — so the channel is pinned
        strictly rather than accepted either way. The hedge that previously
        tolerated a print-then-return channel was written under a wrong
        ownership belief and would have let a regression back to rc=0 pass.
        """
        plan = self._plan_with("missing")
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")
        _patch_triage(monkeypatch, plan, state)
        args = _fake_args(complete=True, strategy=self._STRATEGY)

        with pytest.raises(PlanGateBlockedError) as excinfo:
            triage_mod.cmd_plan_triage(args)

        assert excinfo.value.default_exit_code == EXIT_BLOCKED
        assert "strategize" in str(excinfo.value).lower()
        # The refusal is on stderr only, and nothing was finalized.
        assert "strategize" not in capsys.readouterr().out.lower()
        assert "last_triage" not in plan["epic_triage_meta"]

    def test_complete_finalizes_when_all_six_are_confirmed(
        self, monkeypatch, capsys
    ) -> None:
        """The gate opens for a genuinely complete run — no over-blocking."""
        plan = _plan_with_enriched_clusters(list(_ALL_SIX), confirmed=True)
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")
        _patch_triage(monkeypatch, plan, state)
        args = _fake_args(complete=True, strategy=self._STRATEGY)

        triage_mod.cmd_plan_triage(args)

        assert "last_triage" in plan["epic_triage_meta"]


# ---------------------------------------------------------------------------
# Tests: every completion refusal exits non-zero on stderr
# ---------------------------------------------------------------------------

_COMPLETION_STRATEGY = (
    "Execute fix-naming cluster first to resolve all naming convention "
    "issues across the codebase. Start with the most impactful files and "
    "work outward. Verify each fix with a scan afterwards. The approach "
    "addresses root causes rather than symptoms. After naming is clean, "
    "move on to the next priority cluster and repeat."
)


def _refuse_stage_gate(monkeypatch, name: str, *, only_stage: str | None = None) -> None:
    """Make one completion gate refuse, optionally only for a named stage.

    The patched gate prints nothing, which is the point: it isolates the call
    site's own fallback text from the guidance a real gate would emit.
    """
    original = getattr(completion_mod, name)

    def _fake(*args, **kwargs):
        if only_stage is not None and kwargs.get("stage") != only_stage:
            return original(*args, **kwargs)
        return False

    monkeypatch.setattr(completion_mod, name, _fake)


def _print_then_refuse(monkeypatch, name: str, guidance: str, *, only_stage: str | None = None) -> None:
    """Make a gate print its guidance and then refuse, as the cores do."""
    original = getattr(completion_mod, name)

    def _fake(*args, **kwargs):
        if only_stage is not None and kwargs.get("stage") != only_stage:
            return original(*args, **kwargs)
        print(guidance)
        return False

    monkeypatch.setattr(completion_mod, name, _fake)


def _print_then_pass(monkeypatch, name: str, benign: str) -> None:
    """Make a gate print a benign recap and succeed."""
    original = getattr(completion_mod, name)

    def _fake(*args, **kwargs):
        result = original(*args, **kwargs)
        print(benign)
        return result if result else True

    monkeypatch.setattr(completion_mod, name, _fake)


def _ready_plan_with_all_six() -> dict:
    """A plan that walks past every stage gate, for isolating later sites."""
    return _plan_with_enriched_clusters(list(_ALL_SIX), confirmed=True)


class TestCompleteRefusalsExitNonZero:
    """A ``--complete`` refusal must never be a zero exit on stdout.

    Every site below printed a red line and ``return``ed: exit 0, and the
    refusal was indistinguishable from progress to whatever drives
    ``plan triage``. Each is now the house refusal — ``refuse_blocked``
    (``EXIT_BLOCKED`` = 3) for a workflow gate, ``refuse_usage``
    (``EXIT_USAGE`` = 2) for malformed input — with the guidance carried on
    the exception so it lands on stderr.
    """

    # -- site: empty queue on a run that never started ----------------------

    def test_a_never_started_queue_refuses_instead_of_claiming_nothing_to_complete(
        self, monkeypatch, capsys
    ) -> None:
        plan = empty_plan()
        plan["queue_order"] = []
        state = _state_with_issues("r1", "r2", "r3")
        _patch_triage(monkeypatch, plan, state)
        args = _fake_args(complete=True, strategy=_COMPLETION_STRATEGY)

        with pytest.raises(PlanGateBlockedError) as excinfo:
            triage_mod.cmd_plan_triage(args)

        assert excinfo.value.default_exit_code == EXIT_BLOCKED
        assert "triage has not started" in str(excinfo.value)
        assert "strategize" in str(excinfo.value)
        assert "last_triage" not in plan["epic_triage_meta"]
        # The refusal is on stderr only; stdout stays free of gate text.
        captured = capsys.readouterr()
        assert "Cannot complete" not in captured.out

    def test_an_emptied_queue_after_a_completed_triage_stays_a_benign_no_op(
        self, monkeypatch, capsys
    ) -> None:
        """The guard against over-blocking.

        ``apply_completion`` purges the triage ids, so an empty queue is
        ambiguous. A finished run must still exit 0 with the notice.
        """
        plan = _plan_with_stages()
        plan["queue_order"] = []
        plan["epic_triage_meta"]["last_triage"] = {"stages": {}}
        state = _state_with_issues("r1")
        _patch_triage(monkeypatch, plan, state)
        args = _fake_args(complete=True, strategy=_COMPLETION_STRATEGY)

        triage_mod.cmd_plan_triage(args)

        out = capsys.readouterr().out
        assert "nothing to complete" in out
        assert "last_triage" in plan["epic_triage_meta"]

    # -- sites: the six stage gates ----------------------------------------

    @pytest.mark.parametrize(
        "gate_name,only_stage,fallback_fragment",
        [
            ("_require_organize_stage_for_complete", None, "organize stage prerequisites"),
            ("_auto_confirm_stage_for_complete", "organize", "organize stage could not be confirmed"),
            ("_require_enrich_stage_for_complete", None, "enrich stage prerequisites"),
            ("_auto_confirm_enrich_for_complete", None, "enrich stage could not be confirmed"),
            ("_require_sense_check_stage_for_complete", None, "sense-check stage prerequisites"),
        ],
    )
    def test_a_refusing_stage_gate_raises_a_gate_instead_of_returning_zero(
        self, monkeypatch, capsys, gate_name, only_stage, fallback_fragment
    ) -> None:
        """Each of the five distinct gate call sites refuses with exit 3.

        ``only_stage`` is set only for ``_auto_confirm_stage_for_complete``,
        the one function shared by two call sites; the ``_require_*`` gates
        take no ``stage`` argument, so sabotaging them unconditionally is
        already call-site specific.
        """
        plan = _ready_plan_with_all_six()
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")
        _patch_triage(monkeypatch, plan, state)
        _refuse_stage_gate(monkeypatch, gate_name, only_stage=only_stage)
        args = _fake_args(
            complete=True,
            strategy=_COMPLETION_STRATEGY,
            attestation="I attest that the clusters are organized and enriched correctly.",
        )

        with pytest.raises(PlanGateBlockedError) as excinfo:
            triage_mod.cmd_plan_triage(args)

        assert excinfo.value.default_exit_code == EXIT_BLOCKED
        assert fallback_fragment in str(excinfo.value)
        assert "last_triage" not in plan["epic_triage_meta"]
        assert fallback_fragment not in capsys.readouterr().out

    def test_the_sense_check_auto_confirm_gate_refuses_with_a_gate(
        self, monkeypatch
    ) -> None:
        """``_auto_confirm_stage_for_complete`` serves organize and sense-check.

        Only the sense-check call is sabotaged, so the conversion of that
        specific call site is what is under test.
        """
        plan = _ready_plan_with_all_six()
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")
        _patch_triage(monkeypatch, plan, state)
        _refuse_stage_gate(monkeypatch, "_auto_confirm_stage_for_complete", only_stage="sense-check")
        args = _fake_args(
            complete=True,
            strategy=_COMPLETION_STRATEGY,
            attestation="I attest that the clusters are organized and enriched correctly.",
        )

        with pytest.raises(PlanGateBlockedError) as excinfo:
            triage_mod.cmd_plan_triage(args)

        assert excinfo.value.default_exit_code == EXIT_BLOCKED
        assert "sense-check stage could not be confirmed" in str(excinfo.value)
        assert "last_triage" not in plan["epic_triage_meta"]

    def test_gate_guidance_moves_onto_the_exception_off_stdout(
        self, monkeypatch, capsys
    ) -> None:
        """The capture half of the conversion.

        A real gate prints several guidance lines then returns falsy. Those
        lines must ride the exception to stderr — not stay on stdout where a
        driver reads them as progress.
        """
        plan = _ready_plan_with_all_six()
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")
        _patch_triage(monkeypatch, plan, state)
        _print_then_refuse(
            monkeypatch,
            "_require_organize_stage_for_complete",
            "  Cannot complete: organize is not done.\n"
            "  Run: amussis plan triage --stage organize",
        )
        args = _fake_args(complete=True, strategy=_COMPLETION_STRATEGY)

        with pytest.raises(PlanGateBlockedError) as excinfo:
            triage_mod.cmd_plan_triage(args)

        message = str(excinfo.value)
        assert "organize is not done" in message
        assert "amussis plan triage --stage organize" in message
        captured = capsys.readouterr()
        assert "organize is not done" not in captured.out

    def test_a_passing_gate_that_prints_keeps_its_output_on_stdout(
        self, monkeypatch, capsys
    ) -> None:
        """Capture must not swallow the benign half.

        The auto-confirm gates print a recap when they SUCCEED. Replay is part
        of the contract, or the conversion would silently delete UX.
        """
        plan = _ready_plan_with_all_six()
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")
        _patch_triage(monkeypatch, plan, state)
        _print_then_pass(
            monkeypatch,
            "_auto_confirm_stage_for_complete",
            "  Organize auto-confirmed with your attestation.",
        )
        args = _fake_args(
            complete=True,
            strategy=_COMPLETION_STRATEGY,
            attestation="I attest that the clusters are organized and enriched correctly.",
        )

        triage_mod.cmd_plan_triage(args)

        assert "auto-confirmed" in capsys.readouterr().out
        assert "last_triage" in plan["epic_triage_meta"]

    # -- site: the cluster/disposition readiness gate ----------------------

    def test_the_cluster_readiness_gate_refuses_non_zero_and_still_persists_recovery(
        self, monkeypatch, capsys
    ) -> None:
        """The recovery record survives; only the exit channel changes.

        An issue outside every cluster is a workflow gate, so it now exits 3 —
        but ``_record_incomplete_recovery`` must still write the missing set,
        because the recovery guidance reads it back.
        """
        plan = _ready_plan_with_all_six()
        # r6 is open but in no cluster: every stage gate passes, readiness
        # refuses on the unclustered-issue branch.
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5", "r6")
        saved: list[dict] = []
        _patch_triage(monkeypatch, plan, state, save_plan_fn=lambda p, *a, **kw: saved.append(p))
        args = _fake_args(complete=True, strategy=_COMPLETION_STRATEGY)

        with pytest.raises(PlanGateBlockedError) as excinfo:
            triage_mod.cmd_plan_triage(args)

        assert excinfo.value.default_exit_code == EXIT_BLOCKED
        assert "no action plan" in str(excinfo.value)
        # The legitimate side effect persisted before the raise.
        assert saved == [plan]
        meta = plan["epic_triage_meta"]
        assert meta.get("undispositioned_issue_ids") == ["r6"]
        assert meta.get("undispositioned_issue_count") == 1
        assert "last_triage" not in meta
        assert "no action plan" not in capsys.readouterr().out

    # -- site: zero cluster coverage ---------------------------------------

    def test_zero_cluster_coverage_refuses_with_a_gate(self, monkeypatch, capsys) -> None:
        """The coverage notice was a refusal wearing a warning's colours."""
        plan = _ready_plan_with_all_six()
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")
        _patch_triage(monkeypatch, plan, state)

        from amussis.engine._plan.triage.validation.completion_decisions import (
            CompletionReadiness,
        )

        monkeypatch.setattr(
            completion_mod,
            "evaluate_completion_readiness",
            lambda *_a, **_k: CompletionReadiness(
                ok=True, organized=0, total=5, open_review_ids=frozenset({"r1"})
            ),
        )
        args = _fake_args(complete=True, strategy=_COMPLETION_STRATEGY)

        with pytest.raises(PlanGateBlockedError) as excinfo:
            triage_mod.cmd_plan_triage(args)

        assert excinfo.value.default_exit_code == EXIT_BLOCKED
        assert "no issues have been organized" in str(excinfo.value)
        assert "5 issues are waiting" in str(excinfo.value)
        assert "last_triage" not in plan["epic_triage_meta"]
        assert "Cannot complete" not in capsys.readouterr().out

    def test_partial_coverage_stays_a_benign_notice_at_exit_zero(
        self, monkeypatch, capsys
    ) -> None:
        """``organized < total`` completes; only the zero case is a refusal."""
        plan = _ready_plan_with_all_six()
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")
        _patch_triage(monkeypatch, plan, state)

        from amussis.engine._plan.triage.validation.completion_decisions import (
            CompletionReadiness,
        )

        monkeypatch.setattr(
            completion_mod,
            "evaluate_completion_readiness",
            lambda *_a, **_k: CompletionReadiness(ok=True, organized=2, total=5),
        )
        args = _fake_args(complete=True, strategy=_COMPLETION_STRATEGY)

        triage_mod.cmd_plan_triage(args)

        out = capsys.readouterr().out
        assert "3/5 issues are not yet in any cluster" in out
        assert "last_triage" in plan["epic_triage_meta"]

    # -- sites: strategy input (usage, exit 2) ------------------------------

    def test_a_missing_strategy_refuses_with_usage(self, monkeypatch, capsys) -> None:
        plan = _ready_plan_with_all_six()
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")
        _patch_triage(monkeypatch, plan, state)
        args = _fake_args(complete=True, strategy=None)

        with pytest.raises(TriageValidationError) as excinfo:
            triage_mod.cmd_plan_triage(args)

        assert excinfo.value.default_exit_code == EXIT_USAGE
        assert "last_triage" not in plan["epic_triage_meta"]
        assert "Cannot complete" not in capsys.readouterr().out

    def test_a_too_short_strategy_refuses_with_usage(self, monkeypatch, capsys) -> None:
        plan = _ready_plan_with_all_six()
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")
        _patch_triage(monkeypatch, plan, state)
        args = _fake_args(complete=True, strategy="do the things")

        with pytest.raises(TriageValidationError) as excinfo:
            triage_mod.cmd_plan_triage(args)

        assert excinfo.value.default_exit_code == EXIT_USAGE
        assert "too short" in str(excinfo.value).lower()
        assert "last_triage" not in plan["epic_triage_meta"]

    def test_strategy_guidance_moves_onto_the_usage_exception(
        self, monkeypatch
    ) -> None:
        """The lookup half of the conversion: ``None`` plus printed guidance."""
        plan = _ready_plan_with_all_six()
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")
        _patch_triage(monkeypatch, plan, state)

        def _refusing_resolver(*_a, **_k):
            print("  Cannot complete: --strategy is required for triage completion.")
            return None

        monkeypatch.setattr(completion_mod, "_resolve_completion_strategy", _refusing_resolver)
        args = _fake_args(complete=True, strategy=None)

        with pytest.raises(TriageValidationError) as excinfo:
            triage_mod.cmd_plan_triage(args)

        assert excinfo.value.default_exit_code == EXIT_USAGE
        assert "--strategy is required" in str(excinfo.value)


class TestConfirmExistingRefusalsExitNonZero:
    """``--confirm-existing`` shared the same print-then-return idiom.

    Its five input refusals collapsed onto one ``None`` sentinel, so a driver
    could not distinguish a missing ``--note`` from a completed fast-track.
    """

    @staticmethod
    def _fast_track_plan(*, clusters: bool = True, prior: bool = True) -> dict:
        plan = _plan_with_enriched_clusters(list(_ALL_SIX), confirmed=True)
        if not clusters:
            plan["clusters"] = {}
        meta = plan["epic_triage_meta"]
        if prior:
            meta["strategy_summary"] = "Fix naming first, then cycles."
        return plan

    @staticmethod
    def _args(**overrides) -> argparse.Namespace:
        defaults = {
            "confirm_existing": True,
            "note": "Fast-tracking the reviewed plan: 2 new issues cited as r1 r2 r3 r4 r5 in the note body.",
            "strategy": _COMPLETION_STRATEGY,
            "confirmed": "I confirm the existing plan structure is still correct for r1 r2 r3 r4 r5.",
        }
        defaults.update(overrides)
        return _fake_args(**defaults)

    def test_a_never_started_fast_track_refuses_with_a_gate(self, monkeypatch, capsys) -> None:
        plan = empty_plan()
        plan["queue_order"] = []
        state = _state_with_issues("r1")
        _patch_triage(monkeypatch, plan, state)

        with pytest.raises(PlanGateBlockedError) as excinfo:
            triage_mod.cmd_plan_triage(self._args())

        assert excinfo.value.default_exit_code == EXIT_BLOCKED
        assert "triage has not started" in str(excinfo.value)
        assert "Cannot confirm existing" not in capsys.readouterr().out

    def test_a_first_run_fast_track_refuses_with_a_gate(self, monkeypatch, capsys) -> None:
        """No prior completed triage means the full flow is required."""
        plan = self._fast_track_plan(prior=False)
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")
        _patch_triage(monkeypatch, plan, state)

        with pytest.raises(PlanGateBlockedError) as excinfo:
            triage_mod.cmd_plan_triage(self._args())

        assert excinfo.value.default_exit_code == EXIT_BLOCKED
        assert "no prior triage has been completed" in str(excinfo.value)
        assert "last_triage" not in plan["epic_triage_meta"]
        assert "no prior triage" not in capsys.readouterr().out.lower()

    def test_a_plan_without_clusters_refuses_with_a_gate(self, monkeypatch, capsys) -> None:
        plan = self._fast_track_plan(clusters=False)
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")
        _patch_triage(monkeypatch, plan, state)

        with pytest.raises(PlanGateBlockedError) as excinfo:
            triage_mod.cmd_plan_triage(self._args())

        assert excinfo.value.default_exit_code == EXIT_BLOCKED
        assert "no clusters with issues exist" in str(excinfo.value)
        assert "full organize flow" in str(excinfo.value)
        assert "last_triage" not in plan["epic_triage_meta"]

    def test_a_missing_note_refuses_with_usage(self, monkeypatch, capsys) -> None:
        plan = self._fast_track_plan()
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")
        _patch_triage(monkeypatch, plan, state)

        with pytest.raises(TriageValidationError) as excinfo:
            triage_mod.cmd_plan_triage(self._args(note=None))

        assert excinfo.value.default_exit_code == EXIT_USAGE
        assert "last_triage" not in plan["epic_triage_meta"]
        assert "Cannot confirm existing" not in capsys.readouterr().out

    def test_a_missing_confirmation_refuses_with_usage(self, monkeypatch) -> None:
        plan = self._fast_track_plan()
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")
        _patch_triage(monkeypatch, plan, state)

        with pytest.raises(TriageValidationError) as excinfo:
            triage_mod.cmd_plan_triage(self._args(confirmed=None))

        assert excinfo.value.default_exit_code == EXIT_USAGE
        assert "last_triage" not in plan["epic_triage_meta"]

    def test_a_missing_strategy_refuses_with_usage(self, monkeypatch) -> None:
        plan = self._fast_track_plan()
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")
        _patch_triage(monkeypatch, plan, state)

        with pytest.raises(TriageValidationError) as excinfo:
            triage_mod.cmd_plan_triage(self._args(strategy=None))

        assert excinfo.value.default_exit_code == EXIT_USAGE
        assert "last_triage" not in plan["epic_triage_meta"]

    def test_unmet_stage_prerequisites_refuse_with_a_gate(self, monkeypatch, capsys) -> None:
        """The context helper raises instead of returning ``None``."""
        plan = self._fast_track_plan()
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")
        _patch_triage(monkeypatch, plan, state)
        monkeypatch.setattr(
            completion_mod,
            "_confirm_existing_stages_valid",
            lambda **_k: False,
        )

        with pytest.raises(PlanGateBlockedError) as excinfo:
            triage_mod.cmd_plan_triage(self._args())

        assert excinfo.value.default_exit_code == EXIT_BLOCKED
        assert "fast-track" in str(excinfo.value)
        assert "last_triage" not in plan["epic_triage_meta"]
        assert "fast-track" not in capsys.readouterr().out


class TestCompletionReplayFidelity:
    """The capture must not cost the operator their colour or their margin.

    ``colorize`` resolves ``sys.stdout`` at call time and gates on
    ``isatty()``. A plain in-memory capture buffer is not a TTY, so a
    captured print renders *without* colour — and replaying that text then
    drops the escapes a terminal user would have seen, along with the first
    line's two-space margin that the capture's ``strip()`` removed. The
    capture buffer therefore mirrors the real stdout's TTY status, and the
    replay is verbatim.

    Both tests drive the REAL core rather than a patched gate:
    ``_confirm_existing_stages_valid`` prints through ``colorize`` on its
    success path and through ``render_decision_message`` on its refusal
    path. Neither monkeypatches ``colorize`` — patching it to an identity
    lambda is exactly how the behaviour stays hidden.
    """

    @staticmethod
    def _tty_stdout(monkeypatch) -> io.StringIO:
        """Replace stdout with one that reports itself as a TTY."""

        class _TtyStdout(io.StringIO):
            def isatty(self) -> bool:
                return True

        monkeypatch.delenv("NO_COLOR", raising=False)
        tty = _TtyStdout()
        monkeypatch.setattr(sys, "stdout", tty)
        return tty

    @staticmethod
    def _services(plan, state, *, new_since_last, resolved_since_last=()):
        """Services whose ``collect_triage_input`` drives ``has_only_additions``."""
        return TriageServices(
            command_runtime=lambda args: _fake_runtime(state),
            load_plan=lambda *a, **kw: plan,
            save_plan=lambda p, *a, **kw: None,
            collect_triage_input=lambda p, s: type(
                "TI",
                (),
                {
                    "open_issues": s.get("issues", {}),
                    "review_issues": {"r1": {"summary": "a naming issue"}},
                    "resolved_issues": {},
                    "new_since_last": list(new_since_last),
                    "resolved_since_last": list(resolved_since_last),
                    "existing_clusters": {},
                },
            )(),
            detect_recurring_patterns=lambda _a, _b: {},
            append_log_entry=lambda *a, **kw: None,
            extract_issue_citations=lambda text, ids: set(),
            build_triage_prompt=lambda si: "prompt",
        )

    @staticmethod
    def _patch(monkeypatch, plan, state, services):
        monkeypatch.setattr(triage_mod, "default_triage_services", lambda: services)
        monkeypatch.setattr(triage_mod, "require_issue_inventory", lambda s: True)

    def test_a_passing_gate_replays_its_coloured_output_verbatim(self, monkeypatch):
        """The success-path recap keeps its escapes and its indentation.

        ``_confirm_existing_stages_valid`` prints the new-issues recap
        through ``colorize`` when the run has only additions, then returns
        True. That recap is informational output, so it has to reach stdout
        exactly as the gate printed it.
        """
        tty = self._tty_stdout(monkeypatch)
        plan = _plan_with_enriched_clusters(list(_ALL_SIX), confirmed=True)
        plan["epic_triage_meta"]["strategy_summary"] = "Fix naming first, then cycles."
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")
        self._patch(
            monkeypatch, plan, state,
            self._services(plan, state, new_since_last=["r1"]),
        )

        args = _fake_args(
            confirm_existing=True, note=None, strategy="same", confirmed=None
        )

        # The fast-track still refuses on the missing --confirmed input, but
        # the recap the gate printed on its SUCCESS path is already out.
        with pytest.raises(TriageValidationError):
            triage_mod.cmd_plan_triage(args)

        replayed = tty.getvalue()
        # escape + the two-space margin, in one assertion.
        assert "\033[36m  1 new issue(s) since last triage:" in replayed
        assert "\033[0m" in replayed
        assert "    * [r1] a naming issue" in replayed

    def test_a_refusing_gate_puts_plain_text_on_the_exception(self, monkeypatch):
        """The exception payload stays plain even though the guidance was coloured.

        The refusals contract is that an exception message is safe to print
        to stderr and to write into a log file, so it carries no escape
        sequences — while stdout keeps the colour.
        """
        tty = self._tty_stdout(monkeypatch)
        plan = _plan_with_enriched_clusters(list(_ALL_SIX), confirmed=True)
        plan["epic_triage_meta"]["strategy_summary"] = "Fix naming first, then cycles."
        # Drop strategize so the stage gate refuses instead of passing.
        del plan["epic_triage_meta"]["triage_stages"]["strategize"]
        state = _state_with_issues("r1", "r2", "r3", "r4", "r5")
        self._patch(
            monkeypatch, plan, state,
            self._services(plan, state, new_since_last=[]),
        )

        args = _fake_args(
            confirm_existing=True, note=None, strategy="same", confirmed=None
        )

        with pytest.raises(PlanGateBlockedError) as excinfo:
            triage_mod.cmd_plan_triage(args)

        message = str(excinfo.value)
        assert "\033[" not in message
        assert "Cannot confirm existing: strategize stage not complete." in message
        assert "amussis plan triage --stage strategize" in message
        # The refusal text never touched stdout.
        assert "Cannot confirm existing" not in tty.getvalue()
