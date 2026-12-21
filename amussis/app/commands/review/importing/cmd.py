"""Import flow helpers for review command."""

from __future__ import annotations

import copy
import hashlib
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, NamedTuple, cast
from uuid import uuid4

from amussis.app.commands.scan.artifacts import (
    REVIEW_BADGE_REMEDIES,
    emit_scorecard_badge,
    enforce_explicit_badge_request,
)
from amussis.app.output import dimensions as reporting_dimensions_mod
from amussis.base.coercions import coerce_count, coerce_mapping, coerce_sequence
from amussis.base.config import ConfigView
from amussis.base.discovery.paths import get_project_root
from amussis.base.discovery.backup_rotation import read_document_bytes
from amussis.base.exception_sets import (
    CommandError,
    PacketValidationError,
    PlanGateBlockedError,
    UsageError,
)
from amussis.base.output.terminal import colorize, safe_display
from amussis.base.shell_quoting import quote_shell_arg
from amussis.engine.plan_state import WORKFLOW_IMPORT_SCORES_ID, has_living_plan, load_plan, plan_path_for_state
from amussis.engine.state_api import load_state_read_only
from amussis.engine.plan_ops import (
    import_scores_meta_matches,
    pending_import_scores_meta,
)
from amussis.engine.assessment_modes import TRUSTED_ASSESSMENT_MODES
from amussis.engine.plan_triage import (
    ProtectedIdsCorrupt,
    protection_refusal_detail,
    require_protected_review_issue_ids,
)
from amussis.state_io import mutate_state, utc_now, work_items_of
from amussis.intelligence import integrity as subjective_integrity_mod
from amussis.intelligence.review.importing.contracts_models import (
    AssessmentImportPolicyModel,
)
from amussis.intelligence.review.importing.contracts_types import (
    NormalizedReviewImportPayload,
    ReviewImportPayload,
)
from amussis.intelligence.review.importing.coverage import (
    ExpectedEvidenceExtraction,
    _parse_retained_packet,
    _read_sha256_matched_bytes,
    bind_expected_evidence_to_reviewed_packet,
    persist_coverage_and_usage,
)
from amussis.intelligence.review.runtime.paths import review_packet_dir
from amussis.intelligence.review.importing.holistic import import_holistic_issues
from amussis.state_score_snapshot import score_snapshot

from amussis.intelligence.review.assessment_integrity import (
    bind_scorecard_subjective_at_target,
    subjective_at_target_dimensions,
)
from amussis.intelligence.review.state_payloads import append_assessment_import_audit
from .flags import (
    ReviewImportConfig,
    build_import_load_config,
    clear_provisional_override_flags,
    imported_assessment_keys,
    mark_manual_override_assessments_provisional,
)
from .output import (
    print_assessment_mode_banner,
    print_assessment_policy_notice,
    print_coverage_warnings,
    print_import_load_errors,
)
from amussis.intelligence.review.importing.parse import (
    ImportPayloadLoadError,
    load_import_issues_data,
    resolve_override_context,
)
from .plan_sync import PlanImportSyncRequest, sync_plan_after_import
from amussis.intelligence.review.importing.policy import (
    assessment_policy_model_from_payload,
    review_anchor_key,
)
from .results import report_review_import_outcome

if TYPE_CHECKING:
    from amussis.state_io import ScanDiff, StateModel

_SCORECARD_SUBJECTIVE_AT_TARGET = bind_scorecard_subjective_at_target(
    reporting_dimensions_mod=reporting_dimensions_mod,
    subjective_integrity_mod=subjective_integrity_mod,
)


def _drift_packet_for_import(import_file) -> dict | None:
    """Return the retained full packet for the payload's blind SHA, or None.

    Drift context: read the payload's declared packet SHA
    (provenance or reviewed_packet), match retained blind bytes by
    content, then resolve the sibling full packet by shared run stamp
    (``holistic_packet_<stamp>.json`` beside ``review_packet_blind_
    <stamp>.json``). The full packet carries
    ``prepared_packet_contract`` — the retrospective flag the reviewer
    cannot self-declare honestly — and its blind transform hashes
    identically for drift evaluation. Falls back to the blind packet
    itself when no sibling exists (contract then reads as absent).
    Any miss degrades to None (no drift check).
    """
    try:
        import json as _json

        raw = _json.loads(Path(import_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    supplied_sha = ""
    for section in ("provenance", "reviewed_packet"):
        block = raw.get(section)
        if isinstance(block, dict):
            candidate = block.get("packet_sha256")
            if isinstance(candidate, str) and candidate.strip():
                supplied_sha = candidate.strip()
                break
    if not supplied_sha:
        return None
    packet_dir = review_packet_dir()
    packet_bytes = _read_sha256_matched_bytes(packet_dir, supplied_sha)
    if packet_bytes is None:
        return None
    blind_packet = _parse_retained_packet(packet_bytes)
    if blind_packet is None:
        return None
    stamp = ""
    try:
        for candidate_file in sorted(packet_dir.glob("review_packet_blind_*.json"), reverse=True):
            try:
                if hashlib.sha256(read_document_bytes(candidate_file)).hexdigest() == supplied_sha:
                    stamp = candidate_file.stem.removeprefix("review_packet_blind_")
                    break
            except (OSError, ValueError):
                continue
    except OSError:
        stamp = ""
    if stamp:
        sibling = packet_dir / f"holistic_packet_{stamp}.json"
        try:
            if sibling.is_file():
                full = _parse_retained_packet(read_document_bytes(sibling))
                if full is not None:
                    return full
        except (OSError, ValueError):
            pass
    return blind_packet


def _resolve_import_payload(
    import_file,
    *,
    lang_name: str,
    import_config: ReviewImportConfig,
    drift_state: dict | None = None,
) -> tuple[NormalizedReviewImportPayload, bool, str | None]:
    """Validate import flags and load payload with policy checks."""
    override_enabled, override_attest = resolve_override_context(
        manual_override=import_config.manual_override,
        manual_attest=import_config.manual_attest,
    )
    try:
        issues_data = load_import_issues_data(
            import_file,
            options=build_import_load_config(
                lang_name=lang_name,
                import_config=import_config,
                override_enabled=override_enabled,
                override_attest=override_attest,
                drift_state=drift_state,
                drift_packet=_drift_packet_for_import(import_file)
                if drift_state is not None and import_config.attested_external
                else None,
                drift_project_root=get_project_root()
                if drift_state is not None and import_config.attested_external
                else None,
            ),
        )
    except ImportPayloadLoadError as exc:
        print_import_load_errors(
            exc.errors,
            import_file=str(import_file),
            colorize_fn=colorize,
        )
        raise PacketValidationError("import payload validation failed") from exc

    return issues_data, override_enabled, override_attest


def _expected_evidence_for_import(
    issues_data: NormalizedReviewImportPayload,
) -> ExpectedEvidenceExtraction:
    """Bind expected evidence against the retained packet the reviewer names.

    Runs once, before the mutation door, so validated evidence is copied into
    state inside the import transaction. The join is content-addressed against
    the immutable blind packets prepare leaves under
    ``.amussis/review_packets`` -- never against ``query.json``, which every
    rendering command (status, scan, next, and this import's own outcome)
    rewrites. A genuinely absent identity, or one that cannot
    be verified here (unreadable matched bytes, an unverifiable HMAC), reads
    as "unknown": the import proceeds with an empty join and null
    ``files_expected`` rather than measuring against a packet the reviewer
    did not necessarily read -- and persisting that unknown never downgrades
    an expectation an earlier import already measured. A supplied identity
    that is malformed/ambiguous or names no retained packet is flagged
    ``identity_failed``: ``--validate-import`` refuses on it instead of
    reporting a pass, while ``--import`` degrades with the same warning.
    """
    return bind_expected_evidence_to_reviewed_packet(
        issues_data,
        project_root=get_project_root(),
        anchor_key=review_anchor_key(),
        packet_dir=review_packet_dir(),
    )


def _build_working_state(state: dict, state_file) -> dict:
    """Return state snapshot used for import mutation/dry-run rendering."""
    state_path = Path(state_file) if state_file is not None else None
    if state_path is not None and state_path.exists():
        return copy.deepcopy(cast(dict, load_state_read_only(state_path)))
    return copy.deepcopy(state)


def _apply_assessment_policy(
    *,
    working_state: StateModel,
    issues_data: NormalizedReviewImportPayload,
    assessment_policy: AssessmentImportPolicyModel,
) -> int:
    """Apply provisional/clear flags based on assessment policy mode."""
    assessment_keys = imported_assessment_keys(issues_data)
    if assessment_policy.mode == "manual_override":
        return mark_manual_override_assessments_provisional(
            working_state,
            assessment_keys=assessment_keys,
        )
    if assessment_policy.mode in TRUSTED_ASSESSMENT_MODES:
        clear_provisional_override_flags(
            working_state,
            assessment_keys=assessment_keys,
        )
    return 0


def _raise_on_partial_skip(diff: Mapping[str, Any], *, allow_partial: bool) -> None:
    """Refuse import when payload skips issues and partial imports are disabled."""
    if diff.get("skipped", 0) <= 0 or allow_partial:
        return
    details_lines: list[str] = []
    for detail in diff.get("skipped_details", []):
        reasons = "; ".join(
            safe_display(reason, limit=0) for reason in detail.get("missing", [])
        )
        details_lines.append(
            f"  #{detail.get('index', '?')} "
            f"({safe_display(detail.get('identifier', '<none>'))}): {reasons}"
        )
    msg = "import produced skipped issue(s); refusing partial import."
    if details_lines:
        msg += "\n" + "\n".join(details_lines)
    msg += "\nFix the payload and retry, or pass --allow-partial to override."
    raise UsageError(msg)


def _append_assessment_import_audit(
    *,
    working_state: dict,
    assessment_policy: AssessmentImportPolicyModel,
    provisional_count: int,
    override_attest: str | None,
    import_file,
    import_payload: NormalizedReviewImportPayload,
) -> None:
    """Record audit metadata for assessment-bearing import payloads."""
    if not assessment_policy.assessments_present:
        return
    provenance = import_payload.get("provenance")
    provenance_dict = provenance if isinstance(provenance, dict) else {}
    reconcile_provenance: dict = {}
    if assessment_policy.mode in TRUSTED_ASSESSMENT_MODES:
        import_id = uuid4().hex
        for dimension in imported_assessment_keys(import_payload):
            payload = coerce_mapping(working_state.get("subjective_assessments")).get(dimension)
            if isinstance(payload, dict):
                payload["assessment_import_id"] = import_id
        reconcile_provenance = {
            "assessment_import_id": import_id,
            "reconciled_scan_count": working_state.get("scan_count", 0),
        }
    assessments = coerce_mapping(working_state.get("subjective_assessments"))
    assessment_timestamps = {
        dimension: assessment["assessed_at"]
        for dimension in sorted(imported_assessment_keys(import_payload))
        if isinstance(assessments, dict)
        and isinstance(assessment := assessments.get(dimension), dict)
        and isinstance(assessment.get("assessed_at"), str)
    }
    append_assessment_import_audit(
        working_state,
        {
            **reconcile_provenance,
            "timestamp": utc_now(),
            "scan_timestamp": str(working_state.get("last_scan", "") or ""),
            "assessment_timestamps": assessment_timestamps,
            "mode": assessment_policy.mode,
            "trusted": bool(assessment_policy.trusted),
            "reason": assessment_policy.reason,
            "override_used": bool(assessment_policy.mode == "manual_override"),
            "attested_external": bool(assessment_policy.mode == "attested_external"),
            "operator_attested": bool(assessment_policy.mode == "operator_attested"),
            "provisional": bool(assessment_policy.mode == "manual_override"),
            "provisional_count": int(provisional_count),
            "attest": (override_attest or "").strip(),
            "import_file": str(import_file),
            "packet_sha256": str(provenance_dict.get("packet_sha256", "")).strip(),
        }
    )


class _ImportCommit(NamedTuple):
    """The document the payload was applied to, plus what the caller reports."""

    state: dict
    diff: ScanDiff
    provisional_count: int


def _apply_import_mutation(
    state: dict,
    *,
    issues_data: NormalizedReviewImportPayload,
    lang_name: str,
    preserve_open_issue_ids: set[str],
    assessment_policy: AssessmentImportPolicyModel,
    override_attest: str | None,
    import_file,
    allow_partial: bool,
    expected_evidence: Mapping[str, tuple[list[str], int]],
    config: ConfigView | None = None,
    packet_binding: str = "none",
    resolve_missing: bool = False,
    scope_full_sweep: bool = False,
) -> _ImportCommit:
    """Apply the review payload to ``state`` in place.

    Runs both on the ``--dry-run`` copy and inside the locked write door, so the
    persisted document is the one the payload was applied to — never a snapshot
    taken before the lock. Refusing a partial import raises here, before the
    door serializes anything, so a refused import writes nothing.

    ``preserve_open_issue_ids`` is read from the plan before the door is
    entered (see ``_protected_review_issue_ids_for_import``), so a corrupt
    protection record refuses the command instead of letting the import
    auto-resolve the issues it holds.
    """
    state_model = cast("StateModel", state)
    diff = import_holistic_issues(
        cast(ReviewImportPayload, issues_data),
        state_model,
        lang_name,
        preserve_open_issue_ids=preserve_open_issue_ids,
        ignore=list(config.ignore) if config is not None else [],
        ignore_metadata=dict(config.ignore_metadata) if config is not None else {},
        resolve_missing=resolve_missing,
        expected_evidence=dict(expected_evidence),
    )
    provisional_count = _apply_assessment_policy(
        working_state=state_model,
        issues_data=issues_data,
        assessment_policy=assessment_policy,
    )
    _raise_on_partial_skip(diff, allow_partial=allow_partial)
    persist_coverage_and_usage(
        state,
        issues_data["dimension_coverage"],
        issues_data["runner_usage"],
        expected_evidence,
        utc_now_fn=utc_now,
        packet_binding=packet_binding,
    )
    _append_assessment_import_audit(
        working_state=state,
        assessment_policy=assessment_policy,
        provisional_count=provisional_count,
        override_attest=override_attest,
        import_file=import_file,
        import_payload=issues_data,
    )
    return _ImportCommit(state=state, diff=diff, provisional_count=provisional_count)


_PERSISTED_CONTENT_KEYS = (
    "last_scan",
    "scan_history",
    "dimension_scores",
    "subjective_assessments",
    "scan_count",
    "dimension_coverage",
    "runner_usage",
)


def _has_persisted_content(state: dict) -> bool:
    """True when a document holds something an import would otherwise lose.

    A pre-scan import can legitimately persist nothing but its self-reported
    coverage or runner usage. That is still content: a concurrent import that
    entered the door with an older snapshot must merge onto it instead of
    replacing the document. Empty defaults (``{}``) are not content, so an
    untouched document is still replaced by the caller's base.
    """
    if work_items_of(state) or coerce_mapping(state.get("issues")):
        return True
    return any(state.get(key) for key in _PERSISTED_CONTENT_KEYS)


def _persist_import_state(
    *,
    state: dict,
    state_file,
    apply,
    assessment_mode: str,
    config: ConfigView | None,
    import_file: str,
    import_payload: NormalizedReviewImportPayload,
) -> _ImportCommit:
    """Commit the import through the locked door, then synchronize the plan.

    ``apply`` is replayed on the document the door just loaded, so an issue a
    concurrent ``scan`` wrote between this command's load and its commit
    survives instead of being overwritten by the pre-race snapshot.

    When disk holds no state at all (the first import before any scan, or an
    in-memory document a caller passed in), the caller's document is the base:
    there is nothing on disk to preserve, and starting from an empty document
    would drop the assessments and issues the caller already had.
    """
    base_state = state

    def _apply_on_current(current: StateModel) -> _ImportCommit:
        document = cast(dict, current)
        if not _has_persisted_content(document):
            document.clear()
            document.update(copy.deepcopy(base_state))
        return apply(document)

    commit = mutate_state(_apply_on_current, state_file)
    state.clear()
    state.update(commit.state)
    sync_plan_after_import(
        state,
        cast(dict, commit.diff),
        assessment_mode,
        request=PlanImportSyncRequest(
            state_file=state_file,
            config=config,
            import_file=import_file,
            import_payload=import_payload,
        ),
    )
    return commit


def _guard_pending_import_scores_match(
    *,
    state: dict,
    state_file,
    import_file: str,
    issues_data: NormalizedReviewImportPayload,
    assessment_policy: AssessmentImportPolicyModel, dry_run: bool = False,
) -> None:
    """Refuse durable imports that do not match the queued score-import batch."""
    if assessment_policy.mode not in TRUSTED_ASSESSMENT_MODES:
        return
    plan_path = plan_path_for_state(Path(state_file))
    if not has_living_plan(plan_path, read_only=dry_run):
        return
    plan = load_plan(plan_path, read_only=dry_run)
    if WORKFLOW_IMPORT_SCORES_ID not in coerce_sequence(plan.get("queue_order")):
        return
    pending_meta = pending_import_scores_meta(plan, cast("StateModel", state))
    matches, reason = import_scores_meta_matches(
        pending_meta,
        import_file=import_file,
        import_payload=dict(issues_data),
    )
    if matches:
        return
    expected_file = ""
    if pending_meta is not None:
        expected_file = pending_meta.import_file.strip()
    raise PlanGateBlockedError(
        "Refusing durable score import: the pending "
        "`workflow::import-scores` task is bound to a different review batch.\n"
        f"  - {reason}\n"
        + (f"Expected queued import file: {expected_file}\n" if expected_file else "")
        + "Use the exact file shown by `amussis next`, or clear the stale workflow item first."
    )


def _has_refreshable_scorecard_context(state: dict) -> bool:
    """Return True when state has scan-backed scorecard context.

    Review imports can run against minimal/synthetic states (for example test
    fixtures or pre-scan workflows). Refreshing the badge from those states can
    overwrite scorecard.png with a misleading partial card.
    """
    from amussis.engine.contracts.state_reads import last_scan_for_lang
    if not last_scan_for_lang(state):
        return False

    dim_scores = state.get("dimension_scores")
    if not isinstance(dim_scores, dict) or not dim_scores:
        return False

    for data in dim_scores.values():
        if not isinstance(data, dict):
            continue
        detectors = coerce_mapping(data.get("detectors"))
        if "subjective_assessment" in detectors:
            continue
        if (coerce_count(data.get("checks")) or 0) <= 0:
            continue
        return True
    return False


def _protected_review_issue_ids_for_import(state_file) -> set[str]:
    """Return user-held review IDs that an import must never auto-resolve.

    An import writes: every open holistic issue the payload no longer mentions
    is moved to ``auto_resolved`` unless it is in this set. Reading the record
    leniently would turn an unreadable record into an empty set, so the exact
    issues the user held would be resolved by a re-import. This is therefore an
    enforcement read: a corrupt record refuses the command instead of widening
    the write. Callers must run it before entering the locked state door.

    The corruption check runs first, so a plan holding nothing but the record
    (or its corruption marker) still refuses. There is deliberately no
    liveness short-circuit: ``has_living_plan`` answers "does this plan have
    queue, overrides or clusters", which is not the same question as "does
    this plan hold protected ids". A plan holding only
    ``protected_review_issue_ids`` is inert by that definition, and reading it
    as empty resolves exactly the issues the user pinned — measured: the held
    issue comes back ``fixed`` after an import that omits it.
    """
    if state_file is None:
        return set()
    plan = load_plan(plan_path_for_state(Path(state_file)), read_only=True)
    try:
        return require_protected_review_issue_ids(plan)
    except ProtectedIdsCorrupt as exc:
        raise PlanGateBlockedError(
            "Cannot import review results: "
            f"{protection_refusal_detail(exc.detail)} Nothing was imported."
        ) from exc


def _refresh_scorecard_after_import(
    *,
    state: dict,
    config: ConfigView | None,
    assessment_policy: AssessmentImportPolicyModel,
) -> bool:
    """Refresh the scorecard badge when a trusted import updates live scores."""
    if not assessment_policy.assessments_present or not assessment_policy.trusted:
        return False
    if not _has_refreshable_scorecard_context(state):
        return False
    badge_args = SimpleNamespace(
        no_badge=False,
        badge_path=None,
        badge_remedies=REVIEW_BADGE_REMEDIES,
    )
    badge_config = config if config is not None else ConfigView.from_mapping({})
    _badge_path, badge_result = emit_scorecard_badge(
        badge_args,
        badge_config,
        state,
    )
    enforce_explicit_badge_request(badge_args, badge_config, badge_result)
    return True


def do_import(
    import_file,
    state,
    lang,
    state_file,
    *,
    import_config: ReviewImportConfig | None = None,
    dry_run: bool = False,
) -> CommandError | None:
    """Import mode: ingest agent-produced issues.

    Returns a deferred badge failure instead of raising it.  The badge refresh
    is a side effect of a successful import; raising here would abort the
    caller before it writes the external session ``submitted`` marker or runs
    the follow-up scan.  The caller re-raises the returned error after its own
    essential work, so an explicitly requested badge still fails the command.
    """
    resolved_import_config = import_config or ReviewImportConfig()
    state_file = Path(state_file) if state_file is not None else None
    issues_data, _override_enabled, override_attest = _resolve_import_payload(
        import_file,
        lang_name=lang.name,
        import_config=resolved_import_config,
        drift_state=state,
    )
    print_coverage_warnings(
        issues_data["_coverage_warnings"],
        colorize_fn=colorize,
    )
    expected_extraction = _expected_evidence_for_import(issues_data)
    print_coverage_warnings(expected_extraction.warnings, colorize_fn=colorize)

    assessment_policy: AssessmentImportPolicyModel = (
        assessment_policy_model_from_payload(issues_data)
    )
    print_assessment_mode_banner(
        assessment_policy.to_dict(),
        colorize_fn=colorize,
    )
    print_assessment_policy_notice(
        assessment_policy.to_dict(),
        import_file=str(import_file),
        colorize_fn=colorize,
    )
    preserve_open_issue_ids = _protected_review_issue_ids_for_import(state_file)
    _guard_pending_import_scores_match(
        state=state,
        state_file=state_file,
        import_file=str(import_file),
        issues_data=issues_data,
        assessment_policy=assessment_policy, dry_run=dry_run,
    )

    prev = score_snapshot(state)

    def _apply(current: dict) -> _ImportCommit:
        return _apply_import_mutation(
            current,
            issues_data=issues_data,
            lang_name=lang.name,
            preserve_open_issue_ids=preserve_open_issue_ids,
            assessment_policy=assessment_policy,
            override_attest=override_attest,
            import_file=import_file,
            allow_partial=resolved_import_config.allow_partial,
            expected_evidence=expected_extraction.evidence,
            config=resolved_import_config.config,
            packet_binding=expected_extraction.packet_binding,
            resolve_missing=resolved_import_config.resolve_missing,
        )

    label = "Holistic review"
    if dry_run:
        display_state = _build_working_state(state, state_file)
        commit = _apply(display_state)
    else:
        commit = _persist_import_state(
            state=state,
            state_file=state_file,
            apply=_apply,
            assessment_mode=assessment_policy.mode,
            config=resolved_import_config.config,
            import_file=str(import_file),
            import_payload=issues_data,
        )
        display_state = state

    diff = commit.diff
    provisional_count = commit.provisional_count
    report_review_import_outcome(
        state=display_state,
        lang_name=lang.name,
        config=resolved_import_config.config,
        diff=cast(dict, diff),
        prev=prev,
        label=label,
        provisional_count=provisional_count,
        assessment_policy=assessment_policy,
        scorecard_subjective_at_target_fn=_SCORECARD_SUBJECTIVE_AT_TARGET,
        write_query_artifact=not dry_run, read_only=dry_run,
    )
    if dry_run:
        return None
    try:
        _refresh_scorecard_after_import(
            state=state,
            config=resolved_import_config.config,
            assessment_policy=assessment_policy,
        )
    except CommandError as exc:
        return exc
    return None


def do_validate_import(
    import_file,
    lang,
    *,
    import_config: ReviewImportConfig | None = None,
) -> None:
    """Validate import payload/policy and print mode without mutating state."""
    resolved_import_config = import_config or ReviewImportConfig()
    override_enabled, override_attest = resolve_override_context(
        manual_override=resolved_import_config.manual_override,
        manual_attest=resolved_import_config.manual_attest,
    )
    try:
        issues_data = load_import_issues_data(
            import_file,
            options=build_import_load_config(
                lang_name=lang.name,
                import_config=resolved_import_config,
                override_enabled=override_enabled,
                override_attest=override_attest,
            ),
        )
    except ImportPayloadLoadError as exc:
        print_import_load_errors(
            exc.errors,
            import_file=str(import_file),
            colorize_fn=colorize,
        )
        raise PacketValidationError("import payload validation failed") from exc

    print_coverage_warnings(
        issues_data["_coverage_warnings"],
        colorize_fn=colorize,
    )
    expected_extraction = _expected_evidence_for_import(issues_data)
    print_coverage_warnings(expected_extraction.warnings, colorize_fn=colorize)
    if expected_extraction.identity_failed:
        reasons = "; ".join(expected_extraction.warnings)
        raise PacketValidationError(
            "reviewed packet identity does not bind to any retained prepared "
            f"packet: {reasons} "
            "Re-copy the packet_sha256 printed by `amussis review --prepare`, "
            "or omit reviewed_packet to record coverage as unknown."
        )
    assessment_policy = assessment_policy_model_from_payload(issues_data)
    print_assessment_mode_banner(
        assessment_policy.to_dict(),
        colorize_fn=colorize,
    )
    print_assessment_policy_notice(
        assessment_policy.to_dict(),
        import_file=str(import_file),
        colorize_fn=colorize,
    )

    issues_count = len(issues_data["issues"])
    print(colorize("\n  Import payload validation passed.", "bold"))
    print(colorize(f"  Issues parsed: {issues_count}", "dim"))
    if assessment_policy.assessments_present:
        count = int(assessment_policy.assessment_count)
        print(colorize(f"  Assessment entries in payload: {count}", "dim"))
    print(colorize("  No state changes were made (--validate-import).", "dim"))
    print(colorize(f"  Next: amussis review --import {quote_shell_arg(str(import_file))}", "cyan"))


__all__ = [
    "ReviewImportConfig",
    "do_import",
    "do_validate_import",
    "subjective_at_target_dimensions",
]
