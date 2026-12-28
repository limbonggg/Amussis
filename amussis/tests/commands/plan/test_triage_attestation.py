"""Tests for smart attestation validation in triage stages."""

from __future__ import annotations

import pytest

import amussis.app.commands.plan.triage.cmd as triage_mod
from amussis.app.commands.plan.triage.confirmations.basic import validate_attestation
from amussis.base.exception_sets import TriageValidationError
from amussis.tests.commands.plan._triage_test_helpers import (
    attestation_plan_with_stages as _plan_with_stages,
    fake_args as _fake_args,
    patch_triage as _patch_triage,
    state_with_issues as _state_with_issues,
)


class TestValidateAttestation:
    def test_validate_observe_requires_dimension(self):
        """Generic text without dimension name is rejected for observe."""
        err = validate_attestation(
            "I have reviewed all issues thoroughly and carefully considered every aspect of the codebase",
            "observe",
            dimensions=["naming", "coupling", "abstraction_fitness"],
        )
        assert err is not None
        assert "dimension" in err.lower()

    def test_validate_observe_accepts_dimension(self):
        """Text mentioning a dimension name passes for observe."""
        err = validate_attestation(
            "I reviewed the naming dimension issues and identified root causes across the codebase modules",
            "observe",
            dimensions=["naming", "coupling"],
        )
        assert err is None

    def test_validate_observe_accepts_underscored_dimension(self):
        """'abstraction fitness' matches dimension 'abstraction_fitness'."""
        err = validate_attestation(
            "I analyzed the abstraction fitness issues carefully and identified patterns across modules in the code",
            "observe",
            dimensions=["abstraction_fitness", "coupling"],
        )
        assert err is None

    def test_validate_reflect_requires_ref(self):
        """Generic text without dimension or cluster name is rejected for reflect."""
        err = validate_attestation(
            "I have formed a strategy that accounts for all issues and patterns in the codebase thoroughly",
            "reflect",
            dimensions=["naming"],
            cluster_names=["fix-naming"],
        )
        assert err is not None
        assert "must reference at least one dimension or cluster name" in err
        assert "naming" in err
        assert "fix-naming" in err

    def test_validate_reflect_accepts_cluster_name(self):
        """Text with cluster name passes for reflect."""
        err = validate_attestation(
            "My strategy accounts for the fix-naming cluster and addresses root causes across the codebase modules",
            "reflect",
            dimensions=["naming"],
            cluster_names=["fix-naming"],
        )
        assert err is None

    def test_validate_reflect_accepts_dimension(self):
        """Text with dimension name passes for reflect."""
        err = validate_attestation(
            "My strategy addresses the naming dimension patterns and recurring issues across the codebase modules",
            "reflect",
            dimensions=["naming"],
            cluster_names=["fix-naming"],
        )
        assert err is None

    def test_validate_organize_requires_cluster(self):
        """Generic text without cluster name is rejected for organize."""
        err = validate_attestation(
            "This plan is correct and I have verified all clusters are properly ordered and enriched thoroughly",
            "organize",
            cluster_names=["fix-naming", "reduce-coupling"],
        )
        assert err is not None
        assert "cluster" in err.lower()

    def test_validate_organize_accepts_cluster(self):
        """Text with cluster name passes for organize."""
        err = validate_attestation(
            "This plan correctly prioritizes fix-naming first and I verified all clusters have steps and descriptions",
            "organize",
            cluster_names=["fix-naming", "reduce-coupling"],
        )
        assert err is None

    def test_validate_organize_rejects_keyword_salad_without_cluster_name(self):
        """Describing the work in generic keywords no longer substitutes for naming a cluster."""
        err = validate_attestation(
            "I organized all review issues into clusters with clear priority ordering, action steps, and dependency decisions grounded in the code.",
            "organize",
            cluster_names=["fix-naming", "reduce-coupling"],
        )
        assert err is not None
        assert "cluster" in err.lower()

    def test_validate_enrich_rejects_keyword_salad_without_cluster_name(self):
        """Executor-ready keywords no longer substitute for naming a cluster."""
        err = validate_attestation(
            "The planned steps are executor-ready with concrete file paths, issue refs, detailed instructions, and effort tags verified against the codebase.",
            "enrich",
            cluster_names=["fix-naming", "reduce-coupling"],
        )
        assert err is not None
        assert "must reference at least one cluster you enriched" in err
        assert "fix-naming, reduce-coupling" in err

    def test_validate_sense_check_rejects_keyword_salad_without_cluster_name(self):
        """Verification keywords no longer substitute for naming a cluster."""
        err = validate_attestation(
            "I verified content and structure, checked cross-cluster dependencies, and confirmed value decisions are safe and accurately recorded.",
            "sense-check",
            cluster_names=["fix-naming", "reduce-coupling"],
        )
        assert err is not None
        assert "must reference at least one cluster you sense-checked" in err
        assert "fix-naming, reduce-coupling" in err

    def test_validate_no_data_passes(self):
        """When no dimensions/clusters provided, validation passes (nothing to check)."""
        err = validate_attestation(
            "I have reviewed everything thoroughly and carefully",
            "observe",
            dimensions=[],
        )
        assert err is None

    def test_validate_reflect_accepts_observe_dimension(self):
        """Observe-stage dimension (not recurring) passes for reflect attestation."""
        err = validate_attestation(
            "My strategy addresses the naming dimension patterns and recurring issues across the codebase modules",
            "reflect",
            dimensions=["naming", "coupling"],
            cluster_names=[],
        )
        assert err is None

    def test_validate_reflect_error_shows_dims_and_clusters(self):
        """Error message for reflect clearly separates dimensions vs cluster names."""
        err = validate_attestation(
            "I have reviewed everything thoroughly and carefully and formed a solid strategy for the codebase issues",
            "reflect",
            dimensions=["naming", "coupling"],
            cluster_names=["fix-naming"],
        )
        assert err is not None
        assert "Valid dimensions:" in err
        assert "Valid clusters:" in err
        assert "naming" in err
        assert "fix-naming" in err


class TestConfirmObserveValidation:
    def test_confirm_observe_rejects_generic_attestation(self, monkeypatch, capsys):
        """Attestation that doesn't mention any dimension is rejected.

        The attestation is the argument being judged, so the diagnostic is a
        usage refusal (exit 2): it names the missing dimension on the
        exception instead of being printed as prose with exit 0.
        """
        plan = _plan_with_stages("observe")
        state = _state_with_issues("r1", "r2", "r3", dimension="naming")
        saved: list[bool] = []

        _patch_triage(
            monkeypatch, plan, state,
            save_plan_fn=lambda p, *a, **kw: saved.append(True),
        )

        attestation = "I have thoroughly reviewed all the issues in this codebase and considered every aspect of the analysis carefully"
        args = _fake_args(confirm="observe", attestation=attestation)
        with pytest.raises(TriageValidationError) as excinfo:
            triage_mod.cmd_plan_triage(args)
        assert excinfo.value.exit_code == 2
        message = str(excinfo.value)
        assert "Attestation must reference at least one dimension from the summary." in message
        assert "Mention one of: naming" in message

        out = capsys.readouterr().out
        assert "OBSERVE" in out
        assert "Attestation must reference" not in out
        obs = plan["epic_triage_meta"]["triage_stages"]["observe"]
        assert "confirmed_at" not in obs
        assert saved == []

    def test_confirm_observe_accepts_specific_attestation(self, monkeypatch, capsys):
        """Attestation that mentions a dimension name is accepted, however short."""
        plan = _plan_with_stages("observe")
        state = _state_with_issues("r1", "r2", "r3", dimension="naming")
        saved = []

        _patch_triage(monkeypatch, plan, state, save_plan_fn=lambda p, *a, **kw: saved.append(True))

        attestation = "reviewed naming"
        args = _fake_args(confirm="observe", attestation=attestation)
        triage_mod.cmd_plan_triage(args)
        out = capsys.readouterr().out
        assert "confirmed" in out.lower()
        obs = plan["epic_triage_meta"]["triage_stages"]["observe"]
        assert obs.get("confirmed_at")
