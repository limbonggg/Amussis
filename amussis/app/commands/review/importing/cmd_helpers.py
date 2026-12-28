"""Pure helpers extracted from review import command orchestration."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import uuid4

from amussis.base.coercions import coerce_count, coerce_mapping
from amussis.base.exception_sets import PacketValidationError
from amussis.engine.assessment_modes import TRUSTED_ASSESSMENT_MODES
from amussis.engine.contracts.state_types import AssessmentImportAuditEntry
from amussis.intelligence.review.importing.contracts_models import (
    AssessmentImportPolicyModel,
)
from amussis.intelligence.review.importing.contracts_types import (
    NormalizedReviewImportPayload,
)
from amussis.intelligence.review.importing.coverage import ExpectedEvidenceExtraction
from amussis.intelligence.review.importing.policy import (
    assessment_policy_model_from_payload,
)

from .flags import ReviewImportConfig, imported_assessment_keys
from .output import (
    print_assessment_mode_banner,
    print_assessment_policy_notice,
    print_coverage_warnings,
)


def _reconcile_import_provenance(
    working_state: dict,
    assessment_policy: AssessmentImportPolicyModel,
    import_payload: NormalizedReviewImportPayload,
) -> AssessmentImportAuditEntry:
    if assessment_policy.mode not in TRUSTED_ASSESSMENT_MODES:
        return {}
    import_id = uuid4().hex
    for dimension in imported_assessment_keys(import_payload):
        payload = coerce_mapping(working_state.get("subjective_assessments")).get(
            dimension
        )
        if isinstance(payload, dict):
            payload["assessment_import_id"] = import_id
    return {
        "assessment_import_id": import_id,
        "reconciled_scan_count": working_state.get("scan_count", 0),
    }


def _assessment_timestamps(
    working_state: dict,
    import_payload: NormalizedReviewImportPayload,
) -> dict[str, str]:
    assessments = coerce_mapping(working_state.get("subjective_assessments"))
    assessment_timestamps: dict[str, str] = {}
    for dimension in sorted(imported_assessment_keys(import_payload)):
        assessment = assessments.get(dimension)
        if isinstance(assessment, dict) and isinstance(
            assessment.get("assessed_at"), str
        ):
            assessment_timestamps[dimension] = assessment["assessed_at"]
    return assessment_timestamps


def _dimension_has_refreshable_context(data: object) -> bool:
    if not isinstance(data, dict):
        return False
    detectors = coerce_mapping(data.get("detectors"))
    if "subjective_assessment" in detectors:
        return False
    return (coerce_count(data.get("checks")) or 0) > 0


def _report_import_preflight(
    import_file: Any,
    issues_data: NormalizedReviewImportPayload,
    *,
    refuse_identity_failed: bool,
    colorize_fn: Any,
    expected_evidence_for_import: Callable[
        [NormalizedReviewImportPayload], ExpectedEvidenceExtraction
    ],
) -> tuple[ExpectedEvidenceExtraction, AssessmentImportPolicyModel]:
    print_coverage_warnings(
        issues_data["_coverage_warnings"], colorize_fn=colorize_fn
    )
    expected_extraction = expected_evidence_for_import(issues_data)
    print_coverage_warnings(expected_extraction.warnings, colorize_fn=colorize_fn)
    if refuse_identity_failed and expected_extraction.identity_failed:
        reasons = "; ".join(expected_extraction.warnings)
        raise PacketValidationError(
            "reviewed packet identity does not bind to any retained prepared "
            f"packet: {reasons} "
            "Re-copy the packet_sha256 printed by `amussis review --prepare`, "
            "or omit reviewed_packet to record coverage as unknown."
        )
    assessment_policy: AssessmentImportPolicyModel = (
        assessment_policy_model_from_payload(issues_data)
    )
    print_assessment_mode_banner(
        assessment_policy.to_dict(),
        colorize_fn=colorize_fn,
    )
    print_assessment_policy_notice(
        assessment_policy.to_dict(),
        import_file=str(import_file),
        colorize_fn=colorize_fn,
    )
    return expected_extraction, assessment_policy


def _run_import_commit(
    *,
    state: dict,
    state_file: Any,
    dry_run: bool,
    issues_data: NormalizedReviewImportPayload,
    lang_name: str,
    import_file: Any,
    assessment_policy: AssessmentImportPolicyModel,
    override_attest: str | None,
    import_config: ReviewImportConfig,
    expected_extraction: ExpectedEvidenceExtraction,
    apply_import_mutation: Callable[..., Any],
    protected_ids_fn: Callable[[dict], set[str]],
    persist_import_state: Callable[..., Any],
    build_working_state: Callable[..., dict],
) -> tuple[dict, Any]:
    def _apply(current: dict) -> Any:
        return apply_import_mutation(
            current,
            issues_data=issues_data,
            lang_name=lang_name,
            preserve_open_issue_ids=protected_ids_fn(current),
            assessment_policy=assessment_policy,
            override_attest=override_attest,
            import_file=import_file,
            allow_partial=import_config.allow_partial,
            expected_evidence=expected_extraction.evidence,
            config=import_config.config,
            packet_binding=expected_extraction.packet_binding,
            resolve_missing=import_config.resolve_missing,
        )

    if dry_run:
        display_state = build_working_state(state, state_file)
        commit = _apply(display_state)
    else:
        commit = persist_import_state(
            state=state,
            state_file=state_file,
            apply=_apply,
            assessment_mode=assessment_policy.mode,
            config=import_config.config,
            import_file=str(import_file),
            import_payload=issues_data,
        )
        display_state = state
    return display_state, commit
