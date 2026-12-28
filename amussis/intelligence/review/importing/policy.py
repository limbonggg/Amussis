"""Assessment import policy and provenance helpers for review imports."""

from __future__ import annotations

import hmac
import re
from copy import copy
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal

from amussis.base.attestation import validate_substantive_attestation
from amussis.intelligence.review.importing.contracts_models import (
    AssessmentImportPolicyModel, AssessmentProvenanceModel,
)
from amussis.intelligence.review.importing.contracts_types import (
    AssessmentImportPolicy,
    NormalizedReviewImportPayload,
    ReviewImportPayload,
)
from amussis.intelligence.review.importing.policy_helpers import (
    _is_sha256_hex,
    _read_packet_bytes,
    _read_sha_matched_packet_bytes,
    _resolve_packet_identity,
    _resolve_packet_path,
    _untrusted_provenance,
    packet_hmac_hex,
)
from amussis.intelligence.review.importing.retrospective import (
    _retrospective_contamination_errors,
)
from amussis.intelligence.review.packet.policy import (
    REVIEW_ANCHOR_ENV,
    review_anchor_key,
)
from amussis.intelligence.review.runtime.paths import (
    legacy_blind_packet_path,
)

ASSESSMENT_POLICY_KEY: Literal["_assessment_policy"] = "_assessment_policy"
BLIND_PROVENANCE_KIND = "blind_review_batch_import"
# Runner names are self-reported metadata; trust comes from the blind-packet
# HMAC/SHA-256, blind=true, and the attestation, so any harness token passes.
_RUNNER_TOKEN_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
ATTESTED_EXTERNAL_ATTEST_EXAMPLE = (
    "This review was completed without seeing prior scores."
)
ASSESSMENT_MODE_LABELS = {
    "none": "issues-only (no assessments in payload)",
    "trusted_internal": "trusted internal (durable scores)",
    "attested_external": "attested external (durable scores)",
    "operator_attested": "operator-attested (durable scores, unverified provenance)",
    "manual_override": "manual override (provisional scores)",
    "issues_only": "issues-only (assessments skipped)",
}


def _provenance_identity_reason(
    provenance: dict[str, Any],
) -> tuple[str, str | None]:
    if not provenance:
        return "", "missing provenance metadata"
    kind = str(provenance.get("kind", "")).strip()
    if kind != BLIND_PROVENANCE_KIND:
        return "", f"unsupported provenance kind: {kind or '<missing>'}"
    if provenance.get("blind") is not True:
        return "", "provenance is not marked blind=true"
    runner = str(provenance.get("runner", "")).strip().lower()
    if not _RUNNER_TOKEN_RE.fullmatch(runner):
        return runner, f"unsupported runner in provenance: {runner or '<missing>'}"
    return runner, None


def _packet_path_hint(
    provenance: dict[str, Any],
) -> tuple[Path | None, str | None]:
    raw_packet_path = provenance.get("packet_path")
    if not isinstance(raw_packet_path, str) or not raw_packet_path.strip():
        return None, None
    packet_path = _resolve_packet_path(raw_packet_path)
    if packet_path is None:
        return None, "blind packet path outside the review packet directory"
    return packet_path, None


def _verify_packet_hmac(
    provenance: dict[str, Any], packet_bytes: bytes
) -> str | None:
    packet_hmac = provenance.get("packet_hmac")
    if not _is_sha256_hex(packet_hmac):
        return "missing or invalid packet_hmac in provenance"
    key = review_anchor_key()
    if key is None:
        return (
            "blind packet HMAC key missing: run `amussis review --init-key` or set "
            f"{REVIEW_ANCHOR_ENV} to at least 32 characters"
        )
    expected_hmac = packet_hmac_hex(packet_bytes, key)
    if not hmac.compare_digest(expected_hmac, packet_hmac.lower()):
        return "blind packet HMAC mismatch"
    return None


def _assessment_provenance_status(
    issues_data: NormalizedReviewImportPayload,
    *,
    import_file: str,
) -> AssessmentProvenanceModel:
    """Evaluate whether assessments come from a trusted blind batch artifact."""
    provenance = issues_data["provenance"]
    runner, reason = _provenance_identity_reason(provenance)
    if reason is not None:
        return _untrusted_provenance(reason, import_file)
    packet_hash = provenance.get("packet_sha256")
    if not _is_sha256_hex(packet_hash):
        return _untrusted_provenance(
            "missing or invalid packet_sha256 in provenance", import_file
        )
    packet_hash = packet_hash.lower()
    packet_path, path_reason = _packet_path_hint(provenance)
    if path_reason is not None:
        return _untrusted_provenance(path_reason, import_file)
    packet_bytes, bytes_reason = _resolve_packet_identity(packet_hash, packet_path)
    if bytes_reason is not None:
        return _untrusted_provenance(bytes_reason, import_file)
    matched_path = packet_path if packet_path is not None else legacy_blind_packet_path()
    hmac_reason = _verify_packet_hmac(provenance, packet_bytes)
    if hmac_reason is not None:
        return _untrusted_provenance(hmac_reason, import_file)
    return AssessmentProvenanceModel(
        trusted=True,
        reason="trusted blind subagent provenance",
        runner=runner,
        packet_path=str(matched_path),
        packet_sha256=packet_hash,
        import_file=import_file,
    )


def validate_attested_external_attestation(attest: str | None) -> str | None:
    """Validate and normalize substantive attestation text for review imports.

    Requires a trimmed statement of at least 10 characters and rejects
    unedited placeholders without requiring magic phrases; trust in
    attested-external mode still comes from blind-packet provenance
    (SHA-256/HMAC), drift, and contamination checks.
    """
    return validate_substantive_attestation(attest)


def _session_baseline_drift_errors(
    issues_data: NormalizedReviewImportPayload,
    *,
    drift_state: object = None,
    drift_packet: object = None,
    drift_project_root: Path | None = None,
) -> list[str]:
    """Evaluate the payload-carried session baseline against current state.

    ``coordinator.evaluate_session_baseline_drift`` was dead
    code (zero callers) while attested imports accepted packets prepared
    against an old HEAD. When the provenance carries a
    ``session_baseline`` (captured at prepare) and the caller supplies
    the current state/packet/root, drift in scan_count, state hash,
    blind-packet content, or git HEAD/worktree refuses the attested
    import. No baseline, or no drift context, means no check — the
    pre-existing behaviour for payloads that never carried one.
    """
    if drift_state is None or drift_packet is None or drift_project_root is None:
        return []
    provenance = issues_data["provenance"]
    baseline = provenance.get("session_baseline")
    if not isinstance(baseline, dict) or not baseline:
        return []
    from amussis.intelligence.review.coordinator import evaluate_session_baseline_drift

    reasons = evaluate_session_baseline_drift(
        expected=baseline,
        state=drift_state,  # type: ignore[arg-type]
        packet=drift_packet,  # type: ignore[arg-type]
        project_root=drift_project_root,
    )
    if not reasons:
        return []
    return [
        "session baseline drift detected; refusing attested import "
        f"({'; '.join(reasons)}). Re-prepare the review packet against "
        "the current codebase and re-run the review."
    ]


def _attest_flag_error(
    *,
    attested_external: bool,
    attested_attest: str | None,
    manual_override: bool,
    manual_attest: str | None,
    operator_attested: bool,
    operator_attest: str | None,
) -> str | None:
    if attested_external and validate_attested_external_attestation(attested_attest) is None:
        return "--attested-external requires a non-empty --attest"
    if operator_attested and validate_attested_external_attestation(operator_attest) is None:
        return "--operator-attested requires a non-empty --attest"
    if manual_override and validate_substantive_attestation(manual_attest) is None:
        return "--manual-override requires --attest"
    return None


def _attested_external_outcome(
    issues_data: NormalizedReviewImportPayload,
    *,
    policy: AssessmentImportPolicyModel,
    provenance_status: AssessmentProvenanceModel,
    attested_attest: str | None,
    drift_state: object,
    drift_packet: object,
    drift_project_root: Path | None,
) -> tuple[NormalizedReviewImportPayload | None, list[str]]:
    drift_errors = _session_baseline_drift_errors(
        issues_data,
        drift_state=drift_state,
        drift_packet=drift_packet,
        drift_project_root=drift_project_root,
    )
    if drift_errors:
        return None, drift_errors
    contamination_errors = _retrospective_contamination_errors(
        issues_data, drift_packet=drift_packet
    )
    if contamination_errors:
        return None, contamination_errors
    return _apply_attested_external_policy(
        issues_data,
        policy=policy,
        provenance_status=provenance_status,
        attested_attest=attested_attest,
    )


def _import_policy_state(
    issues_data: NormalizedReviewImportPayload,
    import_file: str,
) -> tuple[bool, AssessmentImportPolicyModel, AssessmentProvenanceModel]:
    assessments = issues_data["assessments"]
    has_assessments = bool(assessments)
    assessment_count = len(assessments) if has_assessments else 0
    provenance_status = _assessment_provenance_status(
        issues_data, import_file=import_file
    )
    policy = AssessmentImportPolicyModel(
        assessments_present=has_assessments,
        assessment_count=int(assessment_count),
        trusted=False,
        mode="none",
        reason="",
        provenance=provenance_status,
    )
    return has_assessments, policy, provenance_status


def _apply_selected_import_policy(
    issues_data: NormalizedReviewImportPayload,
    *,
    policy: AssessmentImportPolicyModel,
    provenance_status: AssessmentProvenanceModel,
    trusted_assessment_source: bool,
    trusted_assessment_label: str | None,
    attested_external: bool,
    attested_attest: str | None,
    operator_attested: bool,
    operator_attest: str | None,
    manual_override: bool,
    manual_attest: str | None,
    drift_state: object,
    drift_packet: object,
    drift_project_root: Path | None,
) -> tuple[NormalizedReviewImportPayload | None, list[str]]:
    if trusted_assessment_source:
        trusted_policy = replace(
            policy,
            mode="trusted_internal",
            trusted=True,
            reason=(trusted_assessment_label or "trusted internal import"),
        )
        return _attach_assessment_policy(issues_data, trusted_policy), []

    if attested_external:
        return _attested_external_outcome(
            issues_data,
            policy=policy,
            provenance_status=provenance_status,
            attested_attest=attested_attest,
            drift_state=drift_state,
            drift_packet=drift_packet,
            drift_project_root=drift_project_root,
        )

    if operator_attested:
        return _apply_operator_attested_policy(
            issues_data,
            policy=policy,
            provenance_status=provenance_status,
            operator_attest=operator_attest,
        )

    if manual_override:
        return _apply_manual_override_policy(
            issues_data,
            policy=policy,
            manual_attest=manual_attest,
        )

    return _apply_issues_only_policy(
        issues_data,
        policy=policy,
        provenance_status=provenance_status,
    )


def apply_assessment_import_policy(
    issues_data: NormalizedReviewImportPayload,
    *,
    import_file: str,
    attested_external: bool,
    attested_attest: str | None,
    manual_override: bool,
    manual_attest: str | None,
    trusted_assessment_source: bool,
    trusted_assessment_label: str | None,
    operator_attested: bool = False,
    operator_attest: str | None = None,
    drift_state: object = None,
    drift_packet: object = None,
    drift_project_root: Path | None = None,
) -> tuple[NormalizedReviewImportPayload | None, list[str]]:
    """Apply trust gating for assessment imports (issues import always allowed)."""
    has_assessments, policy, provenance_status = _import_policy_state(
        issues_data, import_file
    )

    # Validate an explicitly chosen score-import mode before anything can
    # short-circuit: on an assessment-free payload the no-assessments return
    # below would otherwise let a missing or junk --attest sail through as
    # issues-only, degrading the flag the operator set into decoration.
    flag_error = _attest_flag_error(
        attested_external=attested_external,
        attested_attest=attested_attest,
        manual_override=manual_override,
        manual_attest=manual_attest,
        operator_attested=operator_attested,
        operator_attest=operator_attest,
    )
    if flag_error is not None:
        return None, [flag_error]

    if not has_assessments:
        return _attach_assessment_policy(issues_data, policy), []

    return _apply_selected_import_policy(
        issues_data,
        policy=policy,
        provenance_status=provenance_status,
        trusted_assessment_source=trusted_assessment_source,
        trusted_assessment_label=trusted_assessment_label,
        attested_external=attested_external,
        attested_attest=attested_attest,
        operator_attested=operator_attested,
        operator_attest=operator_attest,
        manual_override=manual_override,
        manual_attest=manual_attest,
        drift_state=drift_state,
        drift_packet=drift_packet,
        drift_project_root=drift_project_root,
    )


def _attach_assessment_policy(
    payload: NormalizedReviewImportPayload,
    policy: AssessmentImportPolicyModel,
) -> NormalizedReviewImportPayload:
    normalized = copy(payload)
    normalized[ASSESSMENT_POLICY_KEY] = policy.to_dict()
    return normalized


def _apply_attested_external_policy(
    issues_data: NormalizedReviewImportPayload,
    *,
    policy: AssessmentImportPolicyModel,
    provenance_status: AssessmentProvenanceModel,
    attested_attest: str | None,
) -> tuple[NormalizedReviewImportPayload | None, list[str]]:
    normalized_attest = validate_attested_external_attestation(attested_attest)
    if normalized_attest is None:
        return None, ["--attested-external requires a non-empty --attest"]
    if provenance_status.trusted is not True:
        return None, [
            "--attested-external requires valid blind packet provenance "
            f"(current status: {provenance_status.reason or 'untrusted provenance'})"
        ]
    attested_policy = replace(
        policy,
        mode="attested_external",
        trusted=True,
        reason="attested external blind subagent provenance",
        attest=normalized_attest,
    )
    return _attach_assessment_policy(issues_data, attested_policy), []


def _apply_operator_attested_policy(
    issues_data: NormalizedReviewImportPayload,
    *,
    policy: AssessmentImportPolicyModel,
    provenance_status: AssessmentProvenanceModel,
    operator_attest: str | None,
) -> tuple[NormalizedReviewImportPayload | None, list[str]]:
    normalized_attest = validate_attested_external_attestation(operator_attest)
    if normalized_attest is None:
        return None, ["--operator-attested requires a non-empty --attest"]
    provenance_reason = provenance_status.reason.strip() or "untrusted provenance"
    operator_policy = replace(
        policy,
        mode="operator_attested",
        trusted=True,
        reason=(
            "operator-attested import without verified provenance "
            f"(durable scores); provenance: {provenance_reason}"
        ),
        attest=normalized_attest,
    )
    return _attach_assessment_policy(issues_data, operator_policy), []


def _apply_manual_override_policy(
    issues_data: NormalizedReviewImportPayload,
    *,
    policy: AssessmentImportPolicyModel,
    manual_attest: str | None,
) -> tuple[NormalizedReviewImportPayload | None, list[str]]:
    normalized_attest = validate_substantive_attestation(manual_attest)
    if normalized_attest is None:
        return None, ["--manual-override requires --attest"]
    override_policy = replace(
        policy,
        mode="manual_override",
        reason="manual override attested by operator",
        attest=normalized_attest,
    )
    return _attach_assessment_policy(issues_data, override_policy), []


def _issues_only_reason(
    issues_data: NormalizedReviewImportPayload,
    *,
    provenance_status: AssessmentProvenanceModel,
) -> str:
    if not issues_data["provenance"]:
        return "missing trusted assessment source; imported issues only"
    provenance_reason = provenance_status.reason.strip()
    if provenance_status.trusted is True:
        return (
            "external imports cannot self-attest trust even when provenance appears valid; "
            "apply assessments via an attested external import (--attested-external)"
        )
    if provenance_reason:
        return (
            "external imports cannot self-attest trust "
            f"({provenance_reason}); apply assessments via an attested external import (--attested-external)"
        )
    return (
        "external imports cannot self-attest trust; "
        "apply assessments via an attested external import (--attested-external)"
    )


def _apply_issues_only_policy(
    issues_data: NormalizedReviewImportPayload,
    *,
    policy: AssessmentImportPolicyModel,
    provenance_status: AssessmentProvenanceModel,
) -> tuple[NormalizedReviewImportPayload, list[str]]:
    issues_only_policy = replace(
        policy,
        mode="issues_only",
        reason=_issues_only_reason(issues_data, provenance_status=provenance_status),
    )
    payload = copy(issues_data)
    payload["assessments"] = {}
    payload[ASSESSMENT_POLICY_KEY] = issues_only_policy.to_dict()
    return payload, []


def assessment_policy_from_payload(
    payload: NormalizedReviewImportPayload | ReviewImportPayload,
) -> AssessmentImportPolicy:
    """Return parsed assessment policy metadata from a loaded import payload."""
    policy = payload.get(ASSESSMENT_POLICY_KEY)
    if isinstance(policy, dict):
        return AssessmentImportPolicyModel.from_mapping(policy).to_dict()
    return AssessmentImportPolicyModel().to_dict()


def assessment_policy_model_from_payload(
    payload: NormalizedReviewImportPayload | ReviewImportPayload,
) -> AssessmentImportPolicyModel:
    """Return typed assessment policy metadata from a loaded import payload."""
    return AssessmentImportPolicyModel.from_mapping(assessment_policy_from_payload(payload))


def assessment_mode_label(policy: AssessmentImportPolicy) -> str:
    """Return a user-facing label for the selected assessment import mode."""
    mode = AssessmentImportPolicyModel.from_mapping(policy).mode.strip().lower()
    return ASSESSMENT_MODE_LABELS.get(mode, f"unknown ({mode or 'none'})")
