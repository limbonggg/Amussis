"""Payload parsing and validation helpers for review imports."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypedDict, cast

from amussis.base.coercions import coerce_optional_str
from amussis.base.discovery.paths import get_project_root
from amussis.base.output.terminal import format_name_list
from amussis.intelligence.review.dimensions import normalize_dimension_name
from amussis.intelligence.review.importing.contracts_models import (
    AssessmentImportPolicyModel,
)
from amussis.intelligence.review.importing.contracts_types import (
    NormalizedReviewImportPayload,
    ReviewIssuePayload,
)
from amussis.intelligence.review.importing.contracts_validation import (
    sanitize_review_issue_payloads,
    validate_review_issue_payload,
)
from amussis.intelligence.review.importing.coverage import (
    _normalize_file_entry,
    _resolved_project_root,
    validate_dimension_coverage,
    validate_runner_usage,
)
from amussis.intelligence.review.importing.payload import (
    normalize_legacy_findings_alias,
    normalize_scores_alias,
)
from amussis.engine.state_api import coerce_assessment_score

from .parse_validation_helpers import (
    _allowed_dimensions_for_lang,
    _allowed_scored_dimensions,
    _assessment_collision_errors,
    _assessment_key_spellings,
    _bare_string_warning_messages,
    _capped_problem_errors,
    _judgment_entry_present,
    _override_mode_conflict_errors,
    _override_partial_conflict_errors,
    _rewrite_dimension_error,
    _sanitize_context_add_item,
    _sanitize_context_header_list,
    _unknown_score_bearing_keys,
)
from .policy import (
    ASSESSMENT_POLICY_KEY,
    apply_assessment_import_policy,
)


class ImportRootPayload(TypedDict, total=False):
    """Top-level import payload shape prior to strict normalization."""

    issues: list[object]
    findings: list[object]
    assessments: dict[str, Any]
    # D-reset: legacy spelling normalized to ``assessments`` at the root
    # boundary (see payload.normalize_scores_alias) with a recorded warning.
    scores: dict[str, Any]
    reviewed_files: list[object]
    review_scope: dict[str, Any]
    provenance: dict[str, Any]
    reviewed_packet: dict[str, Any]
    dimension_notes: dict[str, Any]
    dimension_judgment: dict[str, Any]
    context_updates: dict[str, Any]
    dimension_coverage: dict[str, Any]
    runner_usage: dict[str, Any]
    _assessment_policy: dict[str, Any]


class ImportPayloadLoadError(ValueError):
    """Raised when review import payload parsing/validation fails."""

    def __init__(self, errors: list[str]) -> None:
        cleaned = [str(error).strip() for error in errors if str(error).strip()]
        self.errors = cleaned
        message = "; ".join(cleaned) if cleaned else "import payload validation failed"
        super().__init__(message)


@dataclass(frozen=True)
class ImportParseOptions:
    """Import parse policy/options bundle.

    ``attested_external`` is typed by the operator (``--attested-external``)
    and pairs with ``--attest`` and valid blind packet provenance.
    ``operator_attested`` is the retroactive recovery path: it pairs with
    ``--attest`` alone, with no provenance requirement.
    ``drift_state``/``drift_packet``/``drift_project_root`` carry the
    session-baseline drift context the app door supplies from
    the loaded state and the retained blind packet; ``None`` disables
    the drift check for library callers that hold neither.
    """

    lang_name: str | None = None
    allow_partial: bool = False
    trusted_assessment_source: bool = False
    trusted_assessment_label: str | None = None
    attested_external: bool = False
    operator_attested: bool = False
    manual_override: bool = False
    manual_attest: str | None = None
    project_root: str | Path | None = None
    drift_state: object = None
    drift_packet: object = None
    drift_project_root: str | Path | None = None


def _coerce_optional_path(value: object) -> Path | None:
    """Normalize an optional path option without inventing one from blanks."""
    if isinstance(value, Path):
        return value
    if isinstance(value, str) and value.strip():
        return Path(value.strip())
    return None


def _coerce_import_parse_options(
    options: ImportParseOptions | None = None,
) -> ImportParseOptions:
    """Resolve import-parse options from the typed dataclass contract."""
    base = options or ImportParseOptions()
    return ImportParseOptions(
        lang_name=coerce_optional_str(base.lang_name),
        allow_partial=bool(base.allow_partial),
        trusted_assessment_source=bool(base.trusted_assessment_source),
        trusted_assessment_label=coerce_optional_str(base.trusted_assessment_label),
        attested_external=bool(base.attested_external),
        manual_override=bool(base.manual_override),
        operator_attested=bool(base.operator_attested),
        manual_attest=coerce_optional_str(base.manual_attest),
        project_root=_coerce_optional_path(base.project_root),
        # Drift context must survive coercion (it was dropped
        # here, making the app-door wiring inert).
        drift_state=base.drift_state,
        drift_packet=base.drift_packet,
        drift_project_root=_coerce_optional_path(base.drift_project_root),
    )


def _normalize_import_payload_shape(
    payload: ImportRootPayload,
) -> tuple[NormalizedReviewImportPayload | None, list[str]]:
    """Normalize payload into required-key contract with strict type checks."""
    errors: list[str] = []
    issues = payload.get("issues")
    if not isinstance(issues, list):
        errors.append("issues must be a JSON array")
        issues = []

    assessments = _coerce_optional_object(payload, key="assessments", errors=errors)
    normalized_reviewed_files = _coerce_reviewed_files(payload, errors=errors)
    review_scope = _coerce_optional_object(payload, key="review_scope", errors=errors)
    provenance = _coerce_optional_object(payload, key="provenance", errors=errors)
    reviewed_packet = _coerce_optional_object(payload, key="reviewed_packet", errors=errors)
    dimension_notes = _coerce_optional_object(payload, key="dimension_notes", errors=errors)
    dimension_judgment = _coerce_optional_object(payload, key="dimension_judgment", errors=errors)
    context_updates = _coerce_optional_object(payload, key="context_updates", errors=errors)
    dimension_coverage = _coerce_optional_object(
        payload, key="dimension_coverage", errors=errors
    )
    runner_usage = _coerce_optional_object(payload, key="runner_usage", errors=errors)

    policy = payload.get(ASSESSMENT_POLICY_KEY)
    normalized_policy = (
        AssessmentImportPolicyModel.from_mapping(policy).to_dict()
        if isinstance(policy, dict)
        else AssessmentImportPolicyModel().to_dict()
    )
    if errors:
        return None, errors
    normalized: NormalizedReviewImportPayload = {
        "issues": _canonicalize_issue_dimensions(issues),
        "assessments": assessments,
        "reviewed_files": normalized_reviewed_files,
        "review_scope": review_scope,
        "provenance": provenance,
        "reviewed_packet": reviewed_packet,
        "dimension_notes": dimension_notes,
        "dimension_judgment": dimension_judgment,
        "context_updates": context_updates,
        "dimension_coverage": dimension_coverage,
        "runner_usage": runner_usage,
        ASSESSMENT_POLICY_KEY: normalized_policy,
        "_coverage_warnings": [],
    }
    return normalized, []

def _canonicalize_issue_dimensions(issues: list[Any]) -> list[Any]:
    """Rewrite each issue's ``dimension`` to the canonical dimension key.

    Downstream, ``holistic_issue_flow.validate_and_build_issues`` compares the
    issue's raw spelling against the raw prompt keys and *skips* the issue when
    they disagree, then stores ``issue["dimension"]`` verbatim in the issue
    detail. An issue written ``naming-quality`` therefore used to be either
    hard-refused here or silently dropped later, and would have been persisted
    under a spelling the store never uses.

    Canonicalising at the boundary — the same normalisation ``store_assessments``
    applies to assessment keys — makes every consumer agree. Entries that are
    not dicts or carry no usable dimension are left untouched so the existing
    schema validation reports them.
    """
    normalized: list[Any] = []
    for entry in issues:
        if not isinstance(entry, dict):
            normalized.append(entry)
            continue
        raw_dimension = entry.get("dimension")
        if not isinstance(raw_dimension, str) or not raw_dimension.strip():
            normalized.append(entry)
            continue
        canonical = normalize_dimension_name(raw_dimension)
        normalized.append(
            {**entry, "dimension": canonical} if canonical else entry
        )
    return normalized


def _coerce_optional_object(
    payload: ImportRootPayload,
    *,
    key: str,
    errors: list[str],
) -> dict[str, Any]:
    """Normalize optional object payload fields to dictionaries."""
    value = payload.get(key)
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    errors.append(f"{key} must be an object when provided")
    return {}


def _coerce_reviewed_files(
    payload: Mapping[str, object], *, errors: list[str]
) -> list[str]:
    """Normalize reviewed_files to trimmed string list."""
    reviewed_files = payload.get("reviewed_files")
    if reviewed_files is None:
        return []
    if isinstance(reviewed_files, list):
        return [
            str(item).strip()
            for item in reviewed_files
            if isinstance(item, str) and str(item).strip()
        ]
    errors.append("reviewed_files must be an array when provided")
    return []


def _sanitize_reviewed_files(
    reviewed_files: list[str],
    *,
    project_root: Path,
) -> tuple[list[str], list[str]]:
    """Drop reviewed-file entries that are not contained in the project.

    Same containment contract as ``dimension_coverage.files_read`` (via
    ``_normalize_file_entry``); survivors keep their normalized identity.
    """
    root = _resolved_project_root(project_root)
    if root is None:
        return [], [
            "reviewed_files could not be validated: project root is unresolvable"
        ]
    cleaned: list[str] = []
    seen: set[str] = set()
    problems: list[str] = []
    for index, raw_file in enumerate(reviewed_files):
        normalized, reason = _normalize_file_entry(raw_file, project_root=root)
        if normalized is None:
            problems.append(f"reviewed_files[{index}]: {reason}: {raw_file!r}")
            continue
        if normalized in seen:
            continue
        seen.add(normalized)
        cleaned.append(normalized)
    return cleaned, problems


def _sanitize_context_updates(
    raw: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """Truncate overlong context headers/descriptions, preserving shape.

    Text under the known keys must be a string: a non-string value is
    dropped with a problem (strict mode refuses the payload; partial
    mode drops it with a warning). Every other shape passes through
    for the downstream store to handle as before.
    """
    problems: list[str] = []
    cleaned: dict[str, Any] = {}
    for dim_name, updates in raw.items():
        if not isinstance(updates, dict):
            cleaned[dim_name] = updates
            continue
        new_updates = dict(updates)
        add = updates.get("add")
        if isinstance(add, list):
            new_updates["add"] = [
                _sanitize_context_add_item(
                    item,
                    label=f"context_updates[{dim_name!r}].add[{index}]",
                    problems=problems,
                )
                for index, item in enumerate(add)
            ]
        for key in ("remove", "settle", "unsettle"):
            headers = updates.get(key)
            if not isinstance(headers, list):
                continue
            new_updates[key] = _sanitize_context_header_list(
                headers,
                label=f"context_updates[{dim_name!r}].{key}",
                problems=problems,
            )
        cleaned[dim_name] = new_updates
    return cleaned, problems


def resolve_override_context(
    *,
    manual_override: bool,
    manual_attest: str | None,
) -> tuple[bool, str | None]:
    """Normalize manual override settings into one explicit decision."""
    override = bool(manual_override)
    attest = manual_attest
    if isinstance(attest, str):
        attest = attest.strip()
    return override, attest


def _validate_holistic_issues_schema(
    issues_data: NormalizedReviewImportPayload,
    *,
    lang_name: str | None = None,
    project_root: Path | None = None,
) -> list[str]:
    """Validate strict holistic issue schema expected by issue import."""
    issues = issues_data["issues"]
    allowed_dimensions = _allowed_dimensions_for_lang(lang_name)
    errors: list[str] = []
    for idx, entry in enumerate(issues):
        _normalized: ReviewIssuePayload | None
        _normalized, entry_errors = validate_review_issue_payload(
            entry,
            label=f"issues[{idx}]",
            allowed_dimensions=allowed_dimensions or None,
            allow_dismissed=True,
            project_root=project_root,
        )
        errors.extend(
            _rewrite_dimension_error(message, lang_name)
            for message in entry_errors
        )
    return errors


def _validate_assessment_scores(
    issues_data: NormalizedReviewImportPayload,
) -> list[str]:
    """Reject assessment entries whose score is not a usable number.

    Numeric strings are deliberately rejected: ``coerce_assessment_score`` (the
    helper the store uses) does not accept them, so accepting them here would
    let the import boundary and the store disagree about the same payload.
    """
    errors: list[str] = []
    assessments = issues_data["assessments"]
    for dim_name in sorted(assessments, key=str):
        payload = assessments[dim_name]
        if coerce_assessment_score(payload) is not None:
            continue
        errors.append(
            f"assessments[{dim_name!r}] has no usable numeric score: {payload!r}; "
            "expected a number between 0 and 100 or an object with a numeric "
            "'score' (numeric strings are not accepted)"
        )
    return errors

def _validate_assessment_dimension_keys(
    issues_data: NormalizedReviewImportPayload,
    *,
    lang_name: str | None,
) -> list[str]:
    """Reject assessment keys that collide after normalisation or name nothing.

    ``store_assessments`` normalises every key before writing it into
    ``subjective_assessments`` and never filters against the dimension set, so
    ``{"naming-quality": 80, "naming_quality": 20}`` validated clean and then
    silently kept whichever entry landed last. A collision is a payload the
    reviewer cannot have meant, so it is refused rather than resolved.

    Unknown keys are refused against the dimensions the language *scores*.
    That set is the language's dimension list
    (``load_dimensions_for_lang(lang)[0]``) -- the same list the scorecard is
    built from and the same whitelist the scoring pool applies. A key that
    passes this check is one the score can land in; a key that fails it is one
    whose score would be stored and never counted, leaving the dimension
    unscored while the import still reports success.

    The prompt map (``load_dimensions_for_lang(lang)[1]``) is deliberately not
    the whitelist: it also carries prompts for dimensions the language does
    not score, so validating against it accepted assessments that no scoring
    path reads.
    """
    assessments = issues_data["assessments"]
    if not assessments:
        return []
    spellings = _assessment_key_spellings(assessments)
    errors = _assessment_collision_errors(spellings)
    if not isinstance(lang_name, str) or not lang_name.strip():
        return errors
    allowed = _allowed_scored_dimensions(lang_name)
    if not allowed:
        return errors
    unknown = sorted(key for key in spellings if key not in allowed)
    if unknown:
        rendered_unknown = ", ".join(repr(key) for key in unknown)
        errors.append(
            "assessments contains dimension(s) that language "
            f"'{lang_name}' does not score: {rendered_unknown}. "
            f"Valid dimensions: {', '.join(sorted(allowed))}. "
            "A score for any other name is stored but never counted, so remove "
            "the key or use one of the listed dimensions."
        )
    return errors

def _load_import_json(import_file: str) -> tuple[object | None, list[str]]:
    """Read import file and parse JSON payload."""
    issues_path = Path(import_file)
    if not issues_path.exists():
        return None, [f"file not found: {import_file}"]
    try:
        return json.loads(issues_path.read_text()), []
    except (json.JSONDecodeError, OSError, UnicodeDecodeError, RecursionError) as exc:
        return None, [f"error reading issues: {exc}"]


def _normalize_import_root_payload(
    raw_payload: object,
) -> tuple[ImportRootPayload | None, list[str]]:
    """Normalize top-level payload shape before strict field validation."""
    payload = {"issues": raw_payload} if isinstance(raw_payload, list) else raw_payload
    if not isinstance(payload, dict):
        return None, ["issues file must contain a JSON array or object"]

    key_error = normalize_legacy_findings_alias(
        payload,
        missing_issues_error="issues object must contain an 'issues' key",
    )
    if key_error is not None:
        return None, [key_error]
    scores_error = normalize_scores_alias(payload)
    if scores_error is not None:
        return None, [scores_error]
    # D-reset backstop: an unknown root key that *looks* score-bearing
    # (``score``, ``subjective``, ``ratings``, ...) must refuse loudly.
    # Silently ignoring it is exactly how cycle-2's assessments vanished:
    # findings landed, scores did not, and nothing said so. Non-score
    # unknown keys stay tolerated for forward compatibility.
    unknown_score_keys = _unknown_score_bearing_keys(payload)
    if unknown_score_keys:
        return None, [
            "payload carries unknown score-bearing root key(s) "
            f"{unknown_score_keys!r}; the canonical key is 'assessments' "
            "(an unknown spelling previously dropped scores silently — "
            "rename it to 'assessments')"
        ]
    return cast(ImportRootPayload, payload), []


def _validate_override_option_conflicts(
    options: ImportParseOptions,
    *,
    override_enabled: bool,
) -> list[str]:
    """Validate mutually exclusive override/attestation option combinations.

    ``--allow-partial`` is refused alongside a manual or attested-external
    attestation because a partial payload plus a hand-written attestation is
    exactly the combination that would durably store scores nobody verified.
    """
    mode_errors = _override_mode_conflict_errors(
        attested_external=options.attested_external,
        operator_attested=options.operator_attested,
        override_enabled=override_enabled,
    )
    if mode_errors:
        return mode_errors
    return _override_partial_conflict_errors(
        allow_partial=options.allow_partial,
        attested_external=options.attested_external,
        operator_attested=options.operator_attested,
        override_enabled=override_enabled,
    )


def _judgment_dimensions_present(
    issues_data: NormalizedReviewImportPayload,
) -> set[str]:
    """Dimensions carrying a non-empty cleaned judgment in the payload.

    Mirrors ``assessments._clean_judgment``'s emptiness rule (strengths,
    dimension_character or score_rationale) without importing the store:
    a bare judgment block of empty strings is not a judgment.
    """
    raw_judgment = issues_data["dimension_judgment"]
    present: set[str] = set()
    for dim_name, entry in raw_judgment.items():
        if not isinstance(dim_name, str) or not isinstance(entry, dict):
            continue
        if _judgment_entry_present(entry):
            present.add(normalize_dimension_name(dim_name))
    present.discard("")
    return present


def _validate_trusted_judgment_presence(
    issues_data: NormalizedReviewImportPayload,
    *,
    trusted_mode: bool = False,
) -> list[str]:
    """Require a judgment per assessed dimension in trusted modes.

    This is the one verdict-presence check that survives: durable-score
    modes need a ``dimension_judgment`` (strengths, dimension_character,
    or score_rationale) for every assessed dimension, so a bare
    ``{dim: 100}`` payload cannot sail through.

    Score-contingent forced findings are deliberately absent. No score
    band requires a same-dimension issue (previously <85), feedback
    evidence (previously <100), or a preventing-higher-score note
    (previously >85): those minimums pressured reviewers to invent
    defects in a genuinely good dimension, and the manufactured findings
    became queue work. Issues actually present are still
    schema-validated by ``_validate_schema_requirements``.
    """
    if not trusted_mode or not issues_data.get("assessments"):
        return []
    judged = _judgment_dimensions_present(issues_data)
    missing_judgment = sorted(
        {
            normalize_dimension_name(str(dim))
            for dim in issues_data["assessments"]
            if isinstance(dim, str)
            and dim.strip()
            and coerce_assessment_score(issues_data["assessments"][dim]) is not None
            and normalize_dimension_name(dim) not in judged
        }
        - {""}
    )
    if not missing_judgment:
        return []
    return [
        "trusted/attested assessments require a dimension_judgment "
        "with non-empty strengths, dimension_character, or "
        "score_rationale for every assessed dimension. "
        f"Missing judgment: {format_name_list(missing_judgment, item_limit=0)}"
    ]


def _validate_schema_requirements(
    issues_data: NormalizedReviewImportPayload,
    *,
    lang_name: str | None,
    allow_partial: bool,
    project_root: Path | None = None,
) -> list[str]:
    """Validate holistic issue schema unless partial imports are enabled."""
    schema_errors = _validate_holistic_issues_schema(
        issues_data, lang_name=lang_name, project_root=project_root
    )
    if not schema_errors or allow_partial:
        return []
    return _capped_problem_errors(
        "issues schema validation failed for holistic import. "
        "Fix payload or rerun with --allow-partial to continue.",
        schema_errors,
        truncated_suffix="additional schema error(s) omitted",
    )


def _validated_review_evidence(
    issues_data: NormalizedReviewImportPayload,
    *,
    lang_name: str | None,
    project_root: Path,
) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """Validate the optional coverage/usage blocks under the language whitelist."""
    valid_dimensions: set[str] = set()
    if issues_data["dimension_coverage"]:
        valid_dimensions = _allowed_scored_dimensions(lang_name)
        valid_dimensions.discard("")

    coverage, coverage_problems = validate_dimension_coverage(
        issues_data["dimension_coverage"],
        valid_dimensions=valid_dimensions,
        project_root=project_root,
    )
    usage, usage_problems = validate_runner_usage(issues_data["runner_usage"])
    return coverage, usage, [*coverage_problems, *usage_problems]


def _load_normalized_import_stage(
    import_file: str,
) -> tuple[NormalizedReviewImportPayload | None, bool, list[str]]:
    """Load JSON, normalize root aliases, and coerce the payload shape."""
    raw_payload, load_errors = _load_import_json(import_file)
    if load_errors:
        return None, False, load_errors
    # Captured before in-place alias normalization pops the key.
    scores_spelling_seen = (
        isinstance(raw_payload, dict)
        and "scores" in raw_payload
        and "assessments" not in raw_payload
    )
    normalized_root, root_errors = _normalize_import_root_payload(raw_payload)
    if root_errors:
        return None, scores_spelling_seen, root_errors
    if normalized_root is None:
        return None, scores_spelling_seen, [
            "issues payload root normalization returned no data"
        ]
    normalized_issues_data, shape_errors = _normalize_import_payload_shape(
        normalized_root
    )
    if shape_errors:
        return None, scores_spelling_seen, shape_errors
    if normalized_issues_data is None:
        return None, scores_spelling_seen, [
            "issues payload normalization returned no data"
        ]
    return normalized_issues_data, scores_spelling_seen, []


def _apply_evidence_stage(
    normalized_issues_data: NormalizedReviewImportPayload,
    resolved_options: ImportParseOptions,
    *,
    project_root: Path,
    scores_spelling_seen: bool,
) -> list[str]:
    """Apply coverage/usage validation and warning assembly to the payload."""
    coverage, usage, evidence_problems = _validated_review_evidence(
        normalized_issues_data,
        lang_name=resolved_options.lang_name,
        project_root=project_root,
    )
    if evidence_problems and not resolved_options.allow_partial:
        return _capped_problem_errors(
            "dimension_coverage/runner_usage validation failed. "
            "Fix payload or rerun with --allow-partial to continue.",
            evidence_problems,
            truncated_suffix="additional evidence error(s) omitted",
        )
    normalized_issues_data["dimension_coverage"] = coverage
    normalized_issues_data["runner_usage"] = usage
    initial_warnings: list[str] = (
        list(evidence_problems) if resolved_options.allow_partial else []
    )
    # D-reset: the ``scores`` spelling was normalized to ``assessments``
    # at the root boundary; record it so the normalization is visible in
    # the import output (the app door prints these unconditionally).
    if scores_spelling_seen:
        initial_warnings.append(
            "payload key 'scores' was normalized to canonical 'assessments' "
            "(write 'assessments' directly)"
        )
    normalized_issues_data["_coverage_warnings"] = initial_warnings
    # Bare-string evidence/related_files normalize to a one-element list;
    # record each normalization as a coverage warning (visible, never
    # silent) without refusing the import.
    bare_string_warnings = _bare_string_warning_messages(
        normalized_issues_data["issues"]
    )
    if bare_string_warnings:
        normalized_issues_data["_coverage_warnings"] = [
            *normalized_issues_data["_coverage_warnings"],
            *bare_string_warnings,
        ]
    return []


def _apply_boundary_stage(
    normalized_issues_data: NormalizedReviewImportPayload,
    resolved_options: ImportParseOptions,
    *,
    project_root: Path,
) -> list[str]:
    """Sanitize issues, reviewed files, and context updates at the boundary."""
    sanitized_issues, issue_problems = sanitize_review_issue_payloads(
        normalized_issues_data["issues"], project_root=project_root
    )
    sanitized_reviewed, reviewed_problems = _sanitize_reviewed_files(
        normalized_issues_data["reviewed_files"], project_root=project_root
    )
    sanitized_context, context_problems = _sanitize_context_updates(
        normalized_issues_data["context_updates"]
    )
    boundary_problems = [*issue_problems, *reviewed_problems, *context_problems]
    if boundary_problems and not resolved_options.allow_partial:
        return _capped_problem_errors(
            "imported path/text validation failed. "
            "Fix payload or rerun with --allow-partial to continue.",
            boundary_problems,
            truncated_suffix="additional error(s) omitted",
        )
    normalized_issues_data["issues"] = cast(
        list[ReviewIssuePayload], sanitized_issues
    )
    normalized_issues_data["reviewed_files"] = sanitized_reviewed
    normalized_issues_data["context_updates"] = sanitized_context
    if boundary_problems:
        normalized_issues_data["_coverage_warnings"] = [
            *normalized_issues_data["_coverage_warnings"],
            *boundary_problems,
        ]
    return []


def _apply_import_policy_stage(
    normalized_issues_data: NormalizedReviewImportPayload,
    resolved_options: ImportParseOptions,
    *,
    import_file: str,
) -> tuple[NormalizedReviewImportPayload | None, list[str]]:
    """Validate scores/options and apply the assessment import policy."""
    assessment_score_errors = _validate_assessment_scores(normalized_issues_data)
    if assessment_score_errors:
        return None, assessment_score_errors

    override_enabled, override_attest = resolve_override_context(
        manual_override=resolved_options.manual_override,
        manual_attest=resolved_options.manual_attest,
    )
    conflict_errors = _validate_override_option_conflicts(
        resolved_options,
        override_enabled=override_enabled,
    )
    if conflict_errors:
        return None, conflict_errors

    drift_root = resolved_options.drift_project_root
    issues_data, policy_errors = apply_assessment_import_policy(
        normalized_issues_data,
        import_file=import_file,
        attested_external=resolved_options.attested_external,
        attested_attest=override_attest,
        manual_override=override_enabled,
        manual_attest=override_attest,
        trusted_assessment_source=resolved_options.trusted_assessment_source,
        trusted_assessment_label=resolved_options.trusted_assessment_label,
        operator_attested=resolved_options.operator_attested,
        operator_attest=override_attest,
        drift_state=resolved_options.drift_state,
        drift_packet=resolved_options.drift_packet,
        drift_project_root=(
            Path(drift_root) if drift_root is not None else None
        ),
    )
    if policy_errors:
        return None, policy_errors
    return issues_data, []


def _validate_post_policy_stage(
    issues_data: NormalizedReviewImportPayload,
    resolved_options: ImportParseOptions,
    *,
    project_root: Path,
) -> list[str]:
    """Validate assessment keys, trusted judgments, and issue schema."""
    assessment_key_errors = _validate_assessment_dimension_keys(
        issues_data,
        lang_name=resolved_options.lang_name,
    )
    if assessment_key_errors:
        return assessment_key_errors

    # Judgment-presence enforcement binds durable-score modes only
    # (trusted_internal / attested_external / operator_attested).
    # Manual override is provisional (its non-empty --attest is enforced
    # by the policy layer); issues-only imports carry no assessments to
    # judge. Trusted derivation comes from the operator's resolved flags
    # only -- never from payload-carried ``_assessment_policy.mode``,
    # which a payload can declare verbatim to spoof its way past
    # enforcement.
    trusted_mode = bool(
        resolved_options.trusted_assessment_source
        or resolved_options.attested_external
        or resolved_options.operator_attested
    )
    judgment_errors = _validate_trusted_judgment_presence(
        issues_data,
        trusted_mode=trusted_mode,
    )
    if judgment_errors:
        return judgment_errors
    return _validate_schema_requirements(
        issues_data,
        lang_name=resolved_options.lang_name,
        allow_partial=resolved_options.allow_partial,
        project_root=project_root,
    )


def _parse_and_validate_import(
    import_file: str,
    *,
    options: ImportParseOptions | None = None,
) -> tuple[NormalizedReviewImportPayload | None, list[str]]:
    """Load, parse, and validate a review import file with filesystem I/O."""
    resolved_options = _coerce_import_parse_options(options)
    normalized_issues_data, scores_spelling_seen, load_stage_errors = (
        _load_normalized_import_stage(import_file)
    )
    if normalized_issues_data is None:
        return None, load_stage_errors

    project_root = (
        Path(resolved_options.project_root)
        if resolved_options.project_root is not None
        else get_project_root()
    )
    evidence_errors = _apply_evidence_stage(
        normalized_issues_data,
        resolved_options,
        project_root=project_root,
        scores_spelling_seen=scores_spelling_seen,
    )
    if evidence_errors:
        return None, evidence_errors
    boundary_errors = _apply_boundary_stage(
        normalized_issues_data,
        resolved_options,
        project_root=project_root,
    )
    if boundary_errors:
        return None, boundary_errors
    issues_data, policy_errors = _apply_import_policy_stage(
        normalized_issues_data,
        resolved_options,
        import_file=import_file,
    )
    if policy_errors:
        return None, policy_errors
    if issues_data is None:
        return None, ["assessment import policy returned no payload"]
    rule_errors = _validate_post_policy_stage(
        issues_data,
        resolved_options,
        project_root=project_root,
    )
    if rule_errors:
        return None, rule_errors
    return issues_data, []


def load_import_issues_data(
    import_file: str,
    *,
    colorize_fn=None,
    options: ImportParseOptions | None = None,
) -> NormalizedReviewImportPayload:
    """Load and normalize review import payload to object format.

    Raises ``ImportPayloadLoadError`` when validation fails.
    """
    resolved_options = _coerce_import_parse_options(options)
    data, errors = _parse_and_validate_import(
        import_file,
        options=resolved_options,
    )
    if errors:
        raise ImportPayloadLoadError(errors)
    if data is None:
        raise ImportPayloadLoadError(["import payload is empty after validation"])
    return data
