"""Private validation and sanitization helpers for review import parsing.

Extracted from ``parse.py`` so the parsing module keeps stage orchestration
readable while these helpers preserve the exact messages, ordering, and
truncation/drop semantics of the original inline logic.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from amussis.intelligence.review.dimensions import normalize_dimension_name
from amussis.intelligence.review.dimensions.data import (
    load_dimensions_for_lang,
    scored_dimensions_for_lang,
)

# Context-update text caps at the import boundary: a header is a short
# title and a description one paragraph; both leave multiples of headroom
# over legitimate reviewer output while refusing unbounded dumps.
_MAX_CONTEXT_HEADER_CHARS = 500
_MAX_CONTEXT_DESCRIPTION_CHARS = 4000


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


def _sanitize_context_add_item(
    item: Any,
    *,
    label: str,
    problems: list[str],
) -> Any:
    """Truncate or drop the text fields of one ``context_updates.add`` entry."""
    if not isinstance(item, dict):
        return item
    new_item = dict(item)
    for field, cap in (
        ("header", _MAX_CONTEXT_HEADER_CHARS),
        ("description", _MAX_CONTEXT_DESCRIPTION_CHARS),
    ):
        if field not in item:
            continue
        truncated = _truncate_context_text(
            item.get(field),
            label=f"{label}.{field}",
            cap=cap,
            problems=problems,
        )
        if truncated is _CONTEXT_TEXT_DROPPED:
            del new_item[field]
        else:
            new_item[field] = truncated
    return new_item


def _sanitize_context_header_list(
    headers: list[Any],
    *,
    label: str,
    problems: list[str],
) -> list[Any]:
    """Truncate or drop header strings in one context-update header list."""
    new_headers: list[Any] = []
    for index, header in enumerate(headers):
        truncated = _truncate_context_text(
            header,
            label=f"{label}[{index}]",
            cap=_MAX_CONTEXT_HEADER_CHARS,
            problems=problems,
        )
        if truncated is not _CONTEXT_TEXT_DROPPED:
            new_headers.append(truncated)
    return new_headers


def _allowed_dimensions_for_lang(lang_name: str | None) -> set[str]:
    """Return canonical dimension prompts for *lang_name* (empty when unset)."""
    if not isinstance(lang_name, str) or not lang_name.strip():
        return set()
    _, dimension_prompts, _ = load_dimensions_for_lang(lang_name)
    return {
        normalize_dimension_name(dimension)
        for dimension in dimension_prompts
        if isinstance(dimension, str)
    }


def _rewrite_dimension_error(message: str, lang_name: str | None) -> str:
    """Rewrite a disallowed-dimension error with the active language name."""
    if "is not allowed" in message and lang_name and "dimension '" in message:
        return message.replace(
            "is not allowed",
            f"is not valid for language '{lang_name}'",
        )
    return message


def _assessment_key_spellings(
    assessments: Mapping[str, Any],
) -> dict[str, list[str]]:
    """Group raw assessment keys by their normalized dimension spelling."""
    spellings: dict[str, list[str]] = {}
    for raw_key in assessments:
        canonical = normalize_dimension_name(str(raw_key))
        spellings.setdefault(canonical, []).append(str(raw_key))
    return spellings


def _assessment_collision_errors(spellings: Mapping[str, list[str]]) -> list[str]:
    """Report normalized assessment keys carrying more than one spelling."""
    errors: list[str] = []
    for canonical in sorted(spellings):
        variants = sorted(set(spellings[canonical]))
        if len(variants) > 1:
            rendered = ", ".join(repr(variant) for variant in variants)
            errors.append(
                f"assessments contains {len(variants)} keys that all normalise to "
                f"{canonical!r}: {rendered}; keep exactly one spelling so no score "
                "is silently overwritten"
            )
    return errors


def _allowed_scored_dimensions(lang_name: str | None) -> set[str]:
    """Return canonical scored dimensions for *lang_name* (empty when unset)."""
    if not isinstance(lang_name, str) or not lang_name.strip():
        return set()
    return {
        normalize_dimension_name(dimension)
        for dimension in scored_dimensions_for_lang(lang_name.strip())
        if isinstance(dimension, str)
    }


_KNOWN_ROOT_KEYS = frozenset(
    {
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
)
_SCORE_BEARING_MARKERS = ("score", "assess", "subjective", "rating", "verdict")


def _unknown_score_bearing_keys(payload: Mapping[object, object]) -> list[str]:
    """Return sorted unknown root keys whose spelling looks score-bearing."""
    unknown: list[str] = []
    for key in payload:
        if key in _KNOWN_ROOT_KEYS or not isinstance(key, str):
            continue
        if any(marker in key.lower() for marker in _SCORE_BEARING_MARKERS):
            unknown.append(key)
    return sorted(unknown)


def _non_empty_text(value: object) -> bool:
    """Return whether *value* is a string with non-whitespace content."""
    return isinstance(value, str) and bool(value.strip())


def _strengths_present(strengths: object) -> bool:
    """Return whether a judgment ``strengths`` field carries content."""
    if isinstance(strengths, list):
        return any(_non_empty_text(item) for item in strengths)
    if isinstance(strengths, str):
        return bool(strengths.strip())
    return False


def _judgment_entry_present(entry: dict[str, Any]) -> bool:
    """Return whether one judgment entry has any non-empty verdict field."""
    if _strengths_present(entry.get("strengths")):
        return True
    return _non_empty_text(entry.get("dimension_character")) or _non_empty_text(
        entry.get("score_rationale")
    )


def _override_mode_conflict_errors(
    *,
    attested_external: bool,
    operator_attested: bool,
    override_enabled: bool,
) -> list[str]:
    """Return the first mutually exclusive override/attestation conflict."""
    if attested_external and override_enabled:
        return ["--attested-external cannot be combined with --manual-override"]
    if operator_attested and attested_external:
        return ["--operator-attested cannot be combined with --attested-external"]
    if operator_attested and override_enabled:
        return ["--operator-attested cannot be combined with --manual-override"]
    return []


def _override_partial_conflict_errors(
    *,
    allow_partial: bool,
    attested_external: bool,
    operator_attested: bool,
    override_enabled: bool,
) -> list[str]:
    """Return the first partial-import conflict with an override/attestation."""
    if operator_attested and allow_partial:
        return [
            "--operator-attested cannot be combined with --allow-partial; "
            "operator-attested score imports require fully valid issues payloads"
        ]
    if attested_external and allow_partial:
        return [
            "--attested-external cannot be combined with --allow-partial; "
            "attested score imports require fully valid issues payloads"
        ]
    if override_enabled and allow_partial:
        return [
            "--manual-override cannot be combined with --allow-partial; "
            "manual score imports require fully valid issues payloads"
        ]
    return []


def _capped_problem_errors(
    heading: str,
    problems: list[str],
    *,
    truncated_suffix: str,
) -> list[str]:
    """Render a refusal heading plus at most ten visible problems."""
    visible = problems[:10]
    remaining = len(problems) - len(visible)
    errors = [heading, *visible]
    if remaining > 0:
        errors.append(f"... {remaining} {truncated_suffix}")
    return errors


def _bare_string_warning_messages(issues: list[Any]) -> list[str]:
    """Build normalization warnings for bare-string issue list fields."""
    warnings: list[str] = []
    for idx, entry in enumerate(issues):
        for field in ("evidence", "related_files"):
            value = entry.get(field)
            if isinstance(value, str) and value.strip():
                warnings.append(
                    f"issues[{idx}].{field} was a bare string; normalized "
                    f"to a one-element list (write it as [{value.strip()!r}])"
                )
    return warnings
