"""Assessment import policy and provenance helpers for review imports."""

from __future__ import annotations

import hashlib
import hmac
import os
from copy import copy
from dataclasses import replace
from pathlib import Path
from typing import Literal, TypeGuard

from amussis.base.attestation import keyword_match_spans, phrase_present
from amussis.intelligence.review.importing.contracts_models import (
    AssessmentImportPolicyModel,
    AssessmentProvenanceModel,
)
from amussis.intelligence.review.importing.contracts_types import (
    AssessmentImportPolicy,
    NormalizedReviewImportPayload,
    ReviewImportPayload,
)

from amussis.intelligence.review.runtime.paths import (
    legacy_blind_packet_path,
    review_packet_dir,
    runtime_project_root,
)

ASSESSMENT_POLICY_KEY: Literal["_assessment_policy"] = "_assessment_policy"
REVIEW_ANCHOR_ENV = "AMUSSIS_REVIEW_ANCHOR_KEY"
BLIND_PROVENANCE_KIND = "blind_review_batch_import"
SUPPORTED_BLIND_REVIEW_RUNNERS = {"codex", "claude", "opencode", "rovodev"}
ATTESTED_EXTERNAL_RUNNERS = {"claude"}
ATTESTED_EXTERNAL_REQUIRED_PHRASES = ("without awareness", "unbiased")
ATTESTED_EXTERNAL_ATTEST_EXAMPLE = (
    "I validated this review was completed without awareness of overall score and is unbiased."
)
ASSESSMENT_MODE_LABELS = {
    "none": "issues-only (no assessments in payload)",
    "trusted_internal": "trusted internal (durable scores)",
    "attested_external": "attested external (durable scores)",
    "operator_attested": "operator-attested (durable scores, unverified provenance)",
    "manual_override": "manual override (provisional scores)",
    "issues_only": "issues-only (assessments skipped)",
}


def _is_sha256_hex(raw: object) -> TypeGuard[str]:
    return (
        isinstance(raw, str)
        and len(raw) == 64
        and all(ch in "0123456789abcdefABCDEF" for ch in raw)
    )


def review_anchor_key() -> bytes | None:
    """Return the operator's blind-packet HMAC key, or ``None`` when unusable.

    A key shorter than 32 characters is treated as absent: a guessable key
    would make the anchor look verified while proving nothing.
    """
    value = os.environ.get(REVIEW_ANCHOR_ENV, "")
    if len(value) < 32:
        return None
    return value.encode()


def packet_hmac_hex(data: bytes, key: bytes) -> str:
    """Return the HMAC-SHA256 of *data* under *key*, as lowercase hex."""
    return hmac.new(key, data, hashlib.sha256).hexdigest()


def _read_packet_bytes(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except OSError:
        return None


def _resolve_packet_path(raw_path: object) -> Path | None:
    """Resolve a caller-supplied packet path inside the retained dir.

    RV-P2-2: packet identity is the SHA-256 content address everywhere.
    A supplied path is accepted only as a *hint* confined to
    ``review_packet_dir`` (or the legacy unstamped path); the bytes are
    then matched by content (see ``_assessment_provenance_status``), so
    two identity systems can no longer disagree about which packet a
    submission used.
    """
    if not isinstance(raw_path, str):
        return None
    text = raw_path.strip()
    if not text:
        return None
    path = Path(text).expanduser()
    resolved_path = path if path.is_absolute() else runtime_project_root() / path
    resolved = resolved_path.resolve()
    if resolved == legacy_blind_packet_path().resolve():
        return resolved
    if resolved.is_relative_to(review_packet_dir().resolve()):
        return resolved
    return None


def _read_sha_matched_packet_bytes(supplied_sha: str) -> bytes | None:
    """Return retained blind-packet bytes whose SHA-256 is *supplied_sha*.

    Content-addressed join (RV-P2-2): the stamped filename is only a
    hint; identity is the bytes themselves. Delegates to the one shared
    implementation (``coverage._read_sha256_matched_bytes``) so provenance
    and coverage can never disagree on which packet a SHA names.
    """
    from amussis.intelligence.review.importing.coverage import (
        _read_sha256_matched_bytes,
    )

    return _read_sha256_matched_bytes(review_packet_dir(), supplied_sha)


def _assessment_provenance_status(
    issues_data: NormalizedReviewImportPayload,
    *,
    import_file: str,
) -> AssessmentProvenanceModel:
    """Evaluate whether assessments come from a trusted blind batch artifact."""
    provenance = issues_data["provenance"]
    if not provenance:
        return AssessmentProvenanceModel(
            trusted=False,
            reason="missing provenance metadata",
            import_file=import_file,
        )

    kind = str(provenance.get("kind", "")).strip()
    if kind != BLIND_PROVENANCE_KIND:
        return AssessmentProvenanceModel(
            trusted=False,
            reason=f"unsupported provenance kind: {kind or '<missing>'}",
            import_file=import_file,
        )

    if provenance.get("blind") is not True:
        return AssessmentProvenanceModel(
            trusted=False,
            reason="provenance is not marked blind=true",
            import_file=import_file,
        )

    runner = str(provenance.get("runner", "")).strip().lower()
    if runner not in SUPPORTED_BLIND_REVIEW_RUNNERS:
        return AssessmentProvenanceModel(
            trusted=False,
            reason=f"unsupported runner in provenance: {runner or '<missing>'}",
            import_file=import_file,
        )

    packet_hash = provenance.get("packet_sha256")
    if not _is_sha256_hex(packet_hash):
        return AssessmentProvenanceModel(
            trusted=False,
            reason="missing or invalid packet_sha256 in provenance",
            import_file=import_file,
        )

    raw_packet_path = provenance.get("packet_path")
    packet_path: Path | None = None
    if isinstance(raw_packet_path, str) and raw_packet_path.strip():
        packet_path = _resolve_packet_path(raw_packet_path)
        if packet_path is None:
            return AssessmentProvenanceModel(
                trusted=False,
                reason="blind packet path outside the review packet directory",
                import_file=import_file,
            )

    # RV-P2-2: identity is the SHA content address. Resolve bytes by
    # content match against the retained packets (the coverage join's
    # rule); a path hint, when given, must name those same bytes.
    packet_bytes = _read_sha_matched_packet_bytes(str(packet_hash))
    if packet_bytes is None and packet_path is not None:
        packet_bytes = _read_packet_bytes(packet_path)
    if packet_bytes is None:
        return AssessmentProvenanceModel(
            trusted=False,
            reason=(
                "blind packet not found or unreadable: no retained packet "
                f"matches packet_sha256 {str(packet_hash)[:12]}..."
            ),
            import_file=import_file,
        )
    observed_hash = hashlib.sha256(packet_bytes).hexdigest()
    if observed_hash != packet_hash:
        return AssessmentProvenanceModel(
            trusted=False,
            reason=(
                "blind packet hash mismatch "
                f"(expected {packet_hash[:12]}..., got {observed_hash[:12]}...)"
            ),
            import_file=import_file,
        )
    _matched_path = packet_path
    if _matched_path is None:
        _matched_path = legacy_blind_packet_path()

    packet_hmac = provenance.get("packet_hmac")
    if not _is_sha256_hex(packet_hmac):
        return AssessmentProvenanceModel(
            trusted=False,
            reason="missing or invalid packet_hmac in provenance",
            import_file=import_file,
        )
    key = review_anchor_key()
    if key is None:
        return AssessmentProvenanceModel(
            trusted=False,
            reason=(
                "blind packet HMAC key missing: set "
                f"{REVIEW_ANCHOR_ENV} to at least 32 characters"
            ),
            import_file=import_file,
        )
    expected_hmac = packet_hmac_hex(packet_bytes, key)
    if not hmac.compare_digest(expected_hmac, packet_hmac.lower()):
        return AssessmentProvenanceModel(
            trusted=False,
            reason="blind packet HMAC mismatch",
            import_file=import_file,
        )

    return AssessmentProvenanceModel(
        trusted=True,
        reason="trusted blind subagent provenance",
        runner=runner,
        packet_path=str(_matched_path),
        packet_sha256=packet_hash,
        import_file=import_file,
    )


def validate_attested_external_attestation(attest: str | None) -> str | None:
    """Validate and normalize attestation text for attested external imports.

    Matches the required phrases with the shared negation-aware matcher:
    bare substrings accepted a statement that negates them ("not ...
    without awareness ... not unbiased"), which then trusted the import as
    attested external. Return normalization, the phrase list, and the
    caller's error wording are unchanged.
    """
    if not isinstance(attest, str) or not attest.strip():
        return None
    text = attest.strip()
    lowered = " ".join(text.lower().split())
    occupied = frozenset(
        index
        for phrase in ATTESTED_EXTERNAL_REQUIRED_PHRASES
        for start, end in keyword_match_spans(phrase, lowered)
        for index in range(start, end)
    )
    if all(
        phrase_present(phrase, lowered, occupied)
        for phrase in ATTESTED_EXTERNAL_REQUIRED_PHRASES
    ):
        return text
    return None


def _session_baseline_drift_errors(
    issues_data: NormalizedReviewImportPayload,
    *,
    drift_state: object = None,
    drift_packet: object = None,
    drift_project_root: Path | None = None,
) -> list[str]:
    """Evaluate the payload-carried session baseline against current state.

    RV-P2-2/D-G: ``coordinator.evaluate_session_baseline_drift`` was dead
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
    from amussis.intelligence.review.coordinator import (
        evaluate_session_baseline_drift,
    )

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


def _retrospective_contamination_errors(
    issues_data: NormalizedReviewImportPayload,
    *,
    drift_packet: object = None,
) -> list[str]:
    """Refuse attested-external when the reviewed packet carried history.

    D-G: retrospective history is prior verdicts. A blind attestation
    ("without awareness ... unbiased") cannot hold for a packet that
    carried it. The flag is derived from the retained packet's
    ``prepared_packet_contract.retrospective`` (stamped by prepare into
    the full packet the import door resolves server-side) — never from
    a payload-self-declared boolean, which a contaminated submission
    would simply omit. Falls back to presence of
    ``historical_review_issues`` in the resolved packet.
    """
    contaminated = False
    if isinstance(drift_packet, dict):
        contract = drift_packet.get("prepared_packet_contract")
        if isinstance(contract, dict) and contract.get("retrospective") is True:
            contaminated = True
        if drift_packet.get("historical_review_issues") is not None:
            contaminated = True
    if contaminated:
        return [
            "--attested-external refused: the reviewed packet carried "
            "retrospective history, so the review was not blind. Re-prepare "
            "with --no-retrospective for an attested-external import, or "
            "use --operator-attested to vouch for it explicitly."
        ]
    return []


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

    # Validate an explicitly chosen score-import mode before anything can
    # short-circuit: on an assessment-free payload the no-assessments return
    # below would otherwise let a missing or junk --attest sail through as
    # issues-only, degrading the flag the operator set into decoration.
    if attested_external and validate_attested_external_attestation(attested_attest) is None:
        return None, [
            "--attested-external requires --attest containing both "
            "'without awareness' and 'unbiased'"
        ]
    if operator_attested and validate_attested_external_attestation(operator_attest) is None:
        return None, [
            "--operator-attested requires --attest containing both "
            "'without awareness' and 'unbiased'"
        ]
    if manual_override and not (isinstance(manual_attest, str) and manual_attest.strip()):
        return None, ["--manual-override requires --attest"]

    if not has_assessments:
        return _attach_assessment_policy(issues_data, policy), []

    if trusted_assessment_source:
        trusted_policy = replace(
            policy,
            mode="trusted_internal",
            trusted=True,
            reason=(trusted_assessment_label or "trusted internal import"),
        )
        return _attach_assessment_policy(issues_data, trusted_policy), []

    if attested_external:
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
        return None, [
            "--attested-external requires --attest containing both "
            "'without awareness' and 'unbiased'"
        ]
    if provenance_status.trusted is not True:
        return None, [
            "--attested-external requires valid blind packet provenance "
            f"(current status: {provenance_status.reason or 'untrusted provenance'})"
        ]
    runner = provenance_status.runner.strip().lower()
    if runner not in ATTESTED_EXTERNAL_RUNNERS:
        return None, [
            "--attested-external currently supports runner='claude' provenance only"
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
        return None, [
            "--operator-attested requires --attest containing both "
            "'without awareness' and 'unbiased'"
        ]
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
    if not isinstance(manual_attest, str) or not manual_attest.strip():
        return None, ["--manual-override requires --attest"]
    override_policy = replace(
        policy,
        mode="manual_override",
        reason="manual override attested by operator",
        attest=manual_attest.strip(),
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
