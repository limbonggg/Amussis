"""Payload parsing and validation helpers for review imports."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypedDict, cast

from amussis.base.coercions import coerce_optional_str
from amussis.base.discovery.paths import get_project_root
from amussis.base.output.terminal import format_name_list, safe_display
from amussis.intelligence.review.dimensions import normalize_dimension_name
from amussis.intelligence.review.dimensions.data import (
    load_dimensions_for_lang,
    scored_dimensions_for_lang,
)
from amussis.intelligence.review.feedback_contract import (
    ASSESSMENT_FEEDBACK_THRESHOLD,
    DIMENSION_NOTE_ISSUES_KEY,
    LOW_SCORE_ISSUE_THRESHOLD,
    score_requires_dimension_issue,
    score_requires_explicit_feedback,
    score_requires_higher_score_note,
)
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
from amussis.engine._state.resolution import coerce_assessment_score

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
    session-baseline drift context (RV-P2-2) the app door supplies from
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
        # RV-P2-2: drift context must survive coercion (it was dropped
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

# Context-update text caps at the import boundary: a header is a short
# title and a description one paragraph; both leave multiples of headroom
# over legitimate reviewer output while refusing unbounded dumps.
_MAX_CONTEXT_HEADER_CHARS = 500
_MAX_CONTEXT_DESCRIPTION_CHARS = 4000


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


_CONTEXT_TEXT_DROPPED = object()


def _truncate_context_text(
    value: object,
    *,
    label: str,
    cap: int,
    problems: list[str],
) -> object:
    """Return ``value`` truncated to ``cap`` chars, recording any truncation.

    A non-string where text is expected is dropped (the sentinel): it
    must never pass through to downstream ``str()`` calls, which would
    turn a JSON array/object into an unbounded repr. Recording the
    problem makes strict mode refuse the whole payload; partial mode
    keeps the cleaned payload with the drop warned.
    """
    if not isinstance(value, str):
        problems.append(
            f"{label} must be a string (got {type(value).__name__}); dropped"
        )
        return _CONTEXT_TEXT_DROPPED
    text = value.strip()
    if len(text) <= cap:
        return value
    problems.append(
        f"{label} exceeds {cap} characters (got {len(text)}); truncated to {cap}"
    )
    return text[:cap]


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
            new_add: list[Any] = []
            for index, item in enumerate(add):
                if not isinstance(item, dict):
                    new_add.append(item)
                    continue
                new_item = dict(item)
                label = f"context_updates[{dim_name!r}].add[{index}]"
                if "header" in item:
                    truncated_header = _truncate_context_text(
                        item.get("header"),
                        label=f"{label}.header",
                        cap=_MAX_CONTEXT_HEADER_CHARS,
                        problems=problems,
                    )
                    if truncated_header is _CONTEXT_TEXT_DROPPED:
                        del new_item["header"]
                    else:
                        new_item["header"] = truncated_header
                if "description" in item:
                    truncated_description = _truncate_context_text(
                        item.get("description"),
                        label=f"{label}.description",
                        cap=_MAX_CONTEXT_DESCRIPTION_CHARS,
                        problems=problems,
                    )
                    if truncated_description is _CONTEXT_TEXT_DROPPED:
                        del new_item["description"]
                    else:
                        new_item["description"] = truncated_description
                new_add.append(new_item)
            new_updates["add"] = new_add
        for key in ("remove", "settle", "unsettle"):
            headers = updates.get(key)
            if not isinstance(headers, list):
                continue
            new_headers: list[Any] = []
            for index, header in enumerate(headers):
                truncated = _truncate_context_text(
                    header,
                    label=f"context_updates[{dim_name!r}].{key}[{index}]",
                    cap=_MAX_CONTEXT_HEADER_CHARS,
                    problems=problems,
                )
                if truncated is not _CONTEXT_TEXT_DROPPED:
                    new_headers.append(truncated)
            new_updates[key] = new_headers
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


def _has_non_empty_strings(items: object) -> bool:
    """Return True when ``items`` is a list with at least one non-empty string."""
    return isinstance(items, list) and any(
        isinstance(item, str) and item.strip() for item in items
    )


def _validate_holistic_issues_schema(
    issues_data: NormalizedReviewImportPayload,
    *,
    lang_name: str | None = None,
    project_root: Path | None = None,
) -> list[str]:
    """Validate strict holistic issue schema expected by issue import."""
    issues = issues_data["issues"]

    allowed_dimensions: set[str] = set()
    if isinstance(lang_name, str) and lang_name.strip():
        _, dimension_prompts, _ = load_dimensions_for_lang(lang_name)
        allowed_dimensions = {
            normalize_dimension_name(dimension)
            for dimension in dimension_prompts
            if isinstance(dimension, str)
        }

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
        for message in entry_errors:
            if (
                "is not allowed" in message
                and lang_name
                and "dimension '" in message
            ):
                message = message.replace(
                    "is not allowed",
                    f"is not valid for language '{lang_name}'",
                )
            errors.append(message)
    return errors


def _feedback_dimensions_from_issues(issues: object) -> set[str]:
    """Return dimensions with explicit improvement guidance in issues payload.

    Names are canonicalised exactly as ``store_assessments`` will canonicalise
    the assessment keys, so ``naming-quality`` on an issue satisfies
    ``naming_quality`` in ``assessments`` instead of being reported missing.
    """
    if not isinstance(issues, list):
        return set()
    dims: set[str] = set()
    for entry in issues:
        if not isinstance(entry, dict):
            continue
        dim = entry.get("dimension")
        if not isinstance(dim, str) or not dim.strip():
            continue
        suggestion = entry.get("suggestion")
        if isinstance(suggestion, str) and suggestion.strip():
            dims.add(normalize_dimension_name(dim))
    dims.discard("")
    return dims


def _feedback_dimensions_from_dimension_notes(dimension_notes: object) -> set[str]:
    """Return dimensions with concrete review evidence in dimension_notes payload.

    Keys are canonicalised for the same reason as
    :func:`_feedback_dimensions_from_issues`.
    """
    if not isinstance(dimension_notes, dict):
        return set()
    dims: set[str] = set()
    for dim, note in dimension_notes.items():
        if not isinstance(dim, str) or not dim.strip():
            continue
        if not isinstance(note, dict):
            continue
        if not _has_non_empty_strings(note.get("evidence")):
            continue
        dims.add(normalize_dimension_name(dim))
    dims.discard("")
    return dims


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

    errors: list[str] = []
    spellings: dict[str, list[str]] = {}
    for raw_key in assessments:
        canonical = normalize_dimension_name(str(raw_key))
        spellings.setdefault(canonical, []).append(str(raw_key))
    for canonical in sorted(spellings):
        variants = sorted(set(spellings[canonical]))
        if len(variants) > 1:
            rendered = ", ".join(repr(variant) for variant in variants)
            errors.append(
                f"assessments contains {len(variants)} keys that all normalise to "
                f"{canonical!r}: {rendered}; keep exactly one spelling so no score "
                "is silently overwritten"
            )

    if not isinstance(lang_name, str) or not lang_name.strip():
        return errors
    allowed = {
        normalize_dimension_name(dimension)
        for dimension in scored_dimensions_for_lang(lang_name.strip())
        if isinstance(dimension, str)
    }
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

def _validate_assessment_feedback(
    issues_data: NormalizedReviewImportPayload,
) -> tuple[list[str], list[str]]:
    """Return dimensions missing required feedback and required low-score issues.

    Both sides of the comparison are canonicalised: the assessment key through
    ``normalize_dimension_name`` and the feedback sources in their helpers. The
    store writes normalised keys, so comparing raw spellings here would refuse
    a payload the store would have accepted.
    """
    assessments = issues_data["assessments"]
    if not assessments:
        return [], []

    issue_dims = _feedback_dimensions_from_issues(issues_data["issues"])
    feedback_dims = set(issue_dims)
    feedback_dims.update(
        _feedback_dimensions_from_dimension_notes(issues_data["dimension_notes"])
    )
    missing_feedback: list[str] = []
    missing_low_score_issues: list[str] = []
    for dim_name, payload in assessments.items():
        if not isinstance(dim_name, str) or not dim_name.strip():
            continue
        score = coerce_assessment_score(payload)
        if score is None:
            continue
        canonical = normalize_dimension_name(dim_name)
        if score_requires_dimension_issue(score) and canonical not in issue_dims:
            missing_low_score_issues.append(
                f"{safe_display(canonical)} ({score:.1f})"
            )
        if score_requires_explicit_feedback(score) and canonical not in feedback_dims:
            missing_feedback.append(f"{safe_display(canonical)} ({score:.1f})")
    return sorted(missing_feedback), sorted(missing_low_score_issues)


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
    _known_root_keys = {
        "issues",
        "findings",
        "assessments",
        "scores",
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
    }
    _score_bearing_markers = ("score", "assess", "subjective", "rating", "verdict")
    _unknown_score_keys = sorted(
        key
        for key in payload
        if key not in _known_root_keys
        and isinstance(key, str)
        and any(marker in key.lower() for marker in _score_bearing_markers)
    )
    if _unknown_score_keys:
        return None, [
            "payload carries unknown score-bearing root key(s) "
            f"{_unknown_score_keys!r}; the canonical key is 'assessments' "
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
    if options.attested_external and override_enabled:
        return ["--attested-external cannot be combined with --manual-override"]
    if options.operator_attested and options.attested_external:
        return ["--operator-attested cannot be combined with --attested-external"]
    if options.operator_attested and override_enabled:
        return ["--operator-attested cannot be combined with --manual-override"]
    if options.operator_attested and options.allow_partial:
        return [
            "--operator-attested cannot be combined with --allow-partial; "
            "operator-attested score imports require fully valid issues payloads"
        ]
    if options.attested_external and options.allow_partial:
        return [
            "--attested-external cannot be combined with --allow-partial; "
            "attested score imports require fully valid issues payloads"
        ]
    if override_enabled and options.allow_partial:
        return [
            "--manual-override cannot be combined with --allow-partial; "
            "manual score imports require fully valid issues payloads"
        ]
    return []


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
        strengths = entry.get("strengths")
        has_strengths = (
            isinstance(strengths, str) and bool(strengths.strip())
        ) or (
            isinstance(strengths, list)
            and any(isinstance(s, str) and s.strip() for s in strengths)
        )
        character = entry.get("dimension_character")
        rationale = entry.get("score_rationale")
        if (
            has_strengths
            or (isinstance(character, str) and character.strip())
            or (isinstance(rationale, str) and rationale.strip())
        ):
            present.add(normalize_dimension_name(dim_name))
    present.discard("")
    return present


def _missing_higher_score_notes(
    issues_data: NormalizedReviewImportPayload,
) -> list[str]:
    """Assessed dimensions above 85 lacking the preventing-higher note."""
    notes = issues_data.get("dimension_notes")
    noted: set[str] = set()
    if isinstance(notes, dict):
        for dim_name, entry in notes.items():
            if not isinstance(dim_name, str) or not isinstance(entry, dict):
                continue
            note_text = entry.get(DIMENSION_NOTE_ISSUES_KEY)
            validation = entry.get("validation")
            if (
                isinstance(note_text, str)
                and note_text.strip()
                or isinstance(validation, str)
                and validation.strip()
            ):
                noted.add(normalize_dimension_name(dim_name))
    noted.discard("")
    missing: list[str] = []
    for dim_name, payload in issues_data.get("assessments", {}).items():
        if not isinstance(dim_name, str) or not dim_name.strip():
            continue
        score = coerce_assessment_score(payload)
        if score is None:
            continue
        canonical = normalize_dimension_name(dim_name)
        if score_requires_higher_score_note(score) and canonical not in noted:
            missing.append(f"{safe_display(canonical)} ({score:.1f})")
    return sorted(missing)


def _validate_feedback_requirements(
    issues_data: NormalizedReviewImportPayload,
    *,
    override_enabled: bool,
    override_attest: str | None,
    trusted_mode: bool = False,
) -> list[str]:
    """Validate feedback and low-score issue requirements.

    RV-P2-1: in trusted/attested modes (durable scores), every assessed
    dimension must carry a judgment and every score above 85 must carry
    the ``issues_preventing_higher_score`` note — the system prompt
    requires both, and a bare ``{dim: 100}`` payload previously sailed
    through. Manual override keeps its attest-waiver (provisional
    scores, operator vouching by hand).
    """
    missing_feedback, missing_low_score_issues = _validate_assessment_feedback(issues_data)
    # Errors accumulate: judgment, low-score, feedback and high-score-note
    # failures are all reported together instead of the first one masking
    # the specific pre-existing messages callers/tests pin.
    errors: list[str] = []
    if trusted_mode and issues_data.get("assessments"):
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
        if missing_judgment:
            errors.append(
                "trusted/attested assessments require a dimension_judgment "
                "with non-empty strengths, dimension_character, or "
                "score_rationale for every assessed dimension. "
                f"Missing judgment: {format_name_list(missing_judgment, item_limit=0)}"
            )
    if missing_low_score_issues:
        if override_enabled:
            if not isinstance(override_attest, str) or not override_attest.strip():
                return ["--manual-override requires --attest"]
            return errors
        errors.append(
            f"assessments below {LOW_SCORE_ISSUE_THRESHOLD:.1f} must include at "
            "least one issue for that same dimension with a concrete suggestion. "
            f"Missing: {format_name_list(missing_low_score_issues, item_limit=0)}"
        )
    if missing_feedback:
        if override_enabled:
            if not isinstance(override_attest, str) or not override_attest.strip():
                return ["--manual-override requires --attest"]
            return errors
        errors.append(
            f"assessments below {ASSESSMENT_FEEDBACK_THRESHOLD:.1f} must include explicit feedback "
            "(issue with same dimension and non-empty suggestion, or "
            "dimension_notes evidence for that dimension). "
            f"Missing: {format_name_list(missing_feedback, item_limit=0)}"
        )
    if trusted_mode and issues_data.get("assessments"):
        missing_notes = _missing_higher_score_notes(issues_data)
        if missing_notes:
            errors.append(
                "assessments above 85.0 must include a non-empty "
                f"{DIMENSION_NOTE_ISSUES_KEY} note in dimension_notes for that "
                f"dimension. Missing: {format_name_list(missing_notes, item_limit=0)}"
            )
    return errors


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
    visible_errors = schema_errors[:10]
    remaining = len(schema_errors) - len(visible_errors)
    errors = [
        "issues schema validation failed for holistic import. "
        "Fix payload or rerun with --allow-partial to continue."
    ]
    errors.extend(visible_errors)
    if remaining > 0:
        errors.append(f"... {remaining} additional schema error(s) omitted")
    return errors


def _validated_review_evidence(
    issues_data: NormalizedReviewImportPayload,
    *,
    lang_name: str | None,
    project_root: Path,
) -> tuple[dict[str, Any], dict[str, Any], list[str]]:
    """Validate the optional coverage/usage blocks under the language whitelist."""
    valid_dimensions: set[str] = set()
    if (
        issues_data["dimension_coverage"]
        and isinstance(lang_name, str)
        and lang_name.strip()
    ):
        valid_dimensions = {
            normalize_dimension_name(dimension)
            for dimension in scored_dimensions_for_lang(lang_name.strip())
            if isinstance(dimension, str)
        }
        valid_dimensions.discard("")

    coverage, coverage_problems = validate_dimension_coverage(
        issues_data["dimension_coverage"],
        valid_dimensions=valid_dimensions,
        project_root=project_root,
    )
    usage, usage_problems = validate_runner_usage(issues_data["runner_usage"])
    return coverage, usage, [*coverage_problems, *usage_problems]


def _parse_and_validate_import(
    import_file: str,
    *,
    options: ImportParseOptions | None = None,
) -> tuple[NormalizedReviewImportPayload | None, list[str]]:
    """Load, parse, and validate a review import file with filesystem I/O."""
    resolved_options = _coerce_import_parse_options(options)

    raw_payload, load_errors = _load_import_json(import_file)
    if load_errors:
        return None, load_errors
    # Captured before in-place alias normalization pops the key.
    _scores_spelling_seen = (
        isinstance(raw_payload, dict)
        and "scores" in raw_payload
        and "assessments" not in raw_payload
    )
    normalized_root, root_errors = _normalize_import_root_payload(raw_payload)
    if root_errors:
        return None, root_errors
    if normalized_root is None:
        return None, ["issues payload root normalization returned no data"]

    normalized_issues_data, shape_errors = _normalize_import_payload_shape(normalized_root)
    if shape_errors:
        return None, shape_errors
    if normalized_issues_data is None:
        return None, ["issues payload normalization returned no data"]

    project_root = (
        Path(resolved_options.project_root)
        if resolved_options.project_root is not None
        else get_project_root()
    )
    coverage, usage, evidence_problems = _validated_review_evidence(
        normalized_issues_data,
        lang_name=resolved_options.lang_name,
        project_root=project_root,
    )
    if evidence_problems and not resolved_options.allow_partial:
        visible_problems = evidence_problems[:10]
        remaining = len(evidence_problems) - len(visible_problems)
        evidence_errors = [
            "dimension_coverage/runner_usage validation failed. "
            "Fix payload or rerun with --allow-partial to continue.",
            *visible_problems,
        ]
        if remaining > 0:
            evidence_errors.append(
                f"... {remaining} additional evidence error(s) omitted"
            )
        return None, evidence_errors
    normalized_issues_data["dimension_coverage"] = coverage
    normalized_issues_data["runner_usage"] = usage
    _initial_warnings: list[str] = (
        list(evidence_problems) if resolved_options.allow_partial else []
    )
    # D-reset: the ``scores`` spelling was normalized to ``assessments``
    # at the root boundary; record it so the normalization is visible in
    # the import output (the app door prints these unconditionally).
    if _scores_spelling_seen:
        _initial_warnings.append(
            "payload key 'scores' was normalized to canonical 'assessments' "
            "(write 'assessments' directly)"
        )
    normalized_issues_data["_coverage_warnings"] = _initial_warnings

    # RV-P1-1: bare-string evidence/related_files normalize to a
    # one-element list; record each normalization as a coverage warning
    # (visible, never silent) without refusing the import.
    _bare_string_warnings: list[str] = []
    for _idx, _entry in enumerate(normalized_issues_data["issues"]):
        for _field in ("evidence", "related_files"):
            _value = _entry.get(_field)
            if isinstance(_value, str) and _value.strip():
                _bare_string_warnings.append(
                    f"issues[{_idx}].{_field} was a bare string; normalized "
                    f"to a one-element list (write it as [{_value.strip()!r}])"
                )
    if _bare_string_warnings:
        normalized_issues_data["_coverage_warnings"] = [
            *normalized_issues_data["_coverage_warnings"],
            *_bare_string_warnings,
        ]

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
        visible_problems = boundary_problems[:10]
        remaining = len(boundary_problems) - len(visible_problems)
        boundary_errors = [
            "imported path/text validation failed. "
            "Fix payload or rerun with --allow-partial to continue.",
            *visible_problems,
        ]
        if remaining > 0:
            boundary_errors.append(
                f"... {remaining} additional error(s) omitted"
            )
        return None, boundary_errors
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

    _drift_root = resolved_options.drift_project_root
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
            Path(_drift_root) if _drift_root is not None else None
        ),
    )
    if policy_errors:
        return None, policy_errors
    if issues_data is None:
        return None, ["assessment import policy returned no payload"]

    assessment_key_errors = _validate_assessment_dimension_keys(
        issues_data,
        lang_name=resolved_options.lang_name,
    )
    if assessment_key_errors:
        return None, assessment_key_errors

    # RV-P2-1: judgment/high-score-note enforcement binds durable-score
    # modes only (trusted_internal / attested_external /
    # operator_attested). Manual override is provisional and keeps its
    # attest waiver; issues-only imports carry no assessments to judge.
    # Trusted derivation comes from the operator's resolved flags only —
    # never from payload-carried ``_assessment_policy.mode``, which a
    # payload can declare verbatim to spoof its way past enforcement.
    _trusted_mode = bool(
        resolved_options.trusted_assessment_source
        or resolved_options.attested_external
        or resolved_options.operator_attested
    )

    feedback_errors = _validate_feedback_requirements(
        issues_data,
        override_enabled=override_enabled,
        override_attest=override_attest,
        trusted_mode=_trusted_mode,
    )
    if feedback_errors:
        return None, feedback_errors

    schema_errors = _validate_schema_requirements(
        issues_data,
        lang_name=resolved_options.lang_name,
        allow_partial=resolved_options.allow_partial,
        project_root=project_root,
    )
    if schema_errors:
        return None, schema_errors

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
