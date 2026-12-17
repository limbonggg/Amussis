"""Direct tests for typed review import contract models."""

from __future__ import annotations

from amussis.intelligence.review.importing.contracts_types import (
    NormalizedReviewImportPayload,
    ReviewImportPayload,
)
from amussis.engine.assessment_modes import (
    assessment_provenance_label,
    is_verified_review_mode,
)
from amussis.intelligence.review.importing.contracts_models import (
    AssessmentImportPolicyModel,
    AssessmentProvenanceModel,
)


def test_assessment_provenance_model_round_trip():
    model = AssessmentProvenanceModel.from_mapping(
        {
            "trusted": True,
            "reason": "trusted blind subagent provenance",
            "import_file": "issues.json",
            "runner": "claude",
            "packet_path": "/tmp/review_packet_blind.json",
            "packet_sha256": "a" * 64,
        }
    )
    dumped = model.to_dict()
    assert dumped["trusted"] is True
    assert dumped["runner"] == "claude"
    assert dumped["packet_path"] == "/tmp/review_packet_blind.json"


def test_assessment_import_policy_model_round_trip():
    model = AssessmentImportPolicyModel.from_mapping(
        {
            "assessments_present": True,
            "assessment_count": 2,
            "trusted": True,
            "mode": "trusted_internal",
            "reason": "trusted internal import",
            "provenance": {
                "trusted": True,
                "reason": "trusted blind subagent provenance",
                "import_file": "issues.json",
            },
        }
    )
    dumped = model.to_dict()
    assert dumped["mode"] == "trusted_internal"
    assert dumped["provenance_label"] == "trusted_internal"
    assert dumped["assessment_count"] == 2
    assert dumped["provenance"]["trusted"] is True


def test_assessment_provenance_label_is_derived_from_mode_not_payload():
    expected = {
        "attested_external": "verified_blind_packet",
        "trusted_internal": "trusted_internal",
        "operator_attested": "operator_attested_unverified",
        "manual_override": "self_declared",
        "issues_only": "none",
        "none": "none",
        "bogus": "unknown",
    }
    for mode, label in expected.items():
        model = AssessmentImportPolicyModel(mode=mode)
        assert model.provenance_label == label
        assert model.to_dict()["provenance_label"] == label
        assert assessment_provenance_label(mode) == label
        spoofed = AssessmentImportPolicyModel.from_mapping(
            {"mode": mode, "provenance_label": "verified_blind_packet"}
        )
        assert spoofed.provenance_label == label

    assert is_verified_review_mode("attested_external") is True
    assert is_verified_review_mode("trusted_internal") is True
    assert is_verified_review_mode("operator_attested") is False
    assert is_verified_review_mode("manual_override") is False
    assert is_verified_review_mode(None) is False


def test_review_import_payload_is_raw_optional_envelope() -> None:
    """Parser validates required keys; raw payload TypedDict should not over-promise."""
    required = set(getattr(ReviewImportPayload, "__required_keys__", set()))
    optional = set(getattr(ReviewImportPayload, "__optional_keys__", set()))
    assert required == set()
    assert {
        "issues",
        "assessments",
        "reviewed_files",
        "review_scope",
        "provenance",
        "reviewed_packet",
        "dimension_notes",
        "dimension_judgment",
        "context_updates",
        "dimension_coverage",
        "runner_usage",
        "_assessment_policy",
        "_coverage_warnings",
    }.issubset(optional)


def test_normalized_review_import_payload_requires_fully_populated_contract() -> None:
    required = set(getattr(NormalizedReviewImportPayload, "__required_keys__", set()))
    assert required == {
        "issues",
        "assessments",
        "reviewed_files",
        "review_scope",
        "reviewed_packet",
        "provenance",
        "dimension_notes",
        "dimension_judgment",
        "context_updates",
        "dimension_coverage",
        "runner_usage",
        "_assessment_policy",
        "_coverage_warnings",
    }
