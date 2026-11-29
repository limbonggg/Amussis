"""Flag/config validation helpers for review import flows."""

from __future__ import annotations

from dataclasses import dataclass

from amussis.engine._state.schema import utc_now
from amussis.intelligence.review.dimensions import normalize_dimension_name
from amussis.intelligence.review.importing.contracts_types import (
    NormalizedReviewImportPayload,
)

from amussis.intelligence.review.importing.parse import ImportParseOptions


@dataclass(frozen=True)
class ReviewImportConfig:
    """Configuration bundle for review import/validate flows.

    ``attested_external`` is normally typed by the operator, but
    ``--external-submit`` also sets it: that flow owns the session, attests on
    the reviewer's behalf, and runs its own coverage gate (which warns before
    honouring ``--allow-partial``). ``external_submit`` marks that origin so the
    flag-conflict rule can refuse a bare typed ``--attested-external
    --allow-partial`` — a hand-written payload nobody verified — without also
    refusing the submit flow's attested payload. Passing ``--attested-external``
    on the submit command changes nothing: the attestation still comes from the
    flow.
    """

    config: dict | None = None
    allow_partial: bool = False
    trusted_assessment_source: bool = False
    trusted_assessment_label: str | None = None
    attested_external: bool = False
    manual_override: bool = False
    manual_attest: str | None = None
    external_submit: bool = False


def build_import_load_config(
    *,
    lang_name: str | None,
    import_config: ReviewImportConfig,
    override_enabled: bool,
    override_attest: str | None,
) -> ImportParseOptions:
    return ImportParseOptions(
        lang_name=lang_name,
        allow_partial=import_config.allow_partial,
        trusted_assessment_source=import_config.trusted_assessment_source,
        trusted_assessment_label=import_config.trusted_assessment_label,
        attested_external=import_config.attested_external,
        manual_override=override_enabled,
        manual_attest=override_attest,
        external_submit=import_config.external_submit,
    )


def imported_assessment_keys(issues_data: NormalizedReviewImportPayload) -> set[str]:
    """Return normalized assessment dimension keys from payload."""
    raw_assessments = issues_data["assessments"]
    keys: set[str] = set()
    for raw_key in raw_assessments:
        normalized = normalize_dimension_name(str(raw_key))
        if normalized:
            keys.add(normalized)
    return keys


def mark_manual_override_assessments_provisional(
    state: dict,
    *,
    assessment_keys: set[str],
) -> int:
    """Mark imported manual override assessments as provisional until next scan."""
    if not assessment_keys:
        return 0
    store = state.get("subjective_assessments")
    if not isinstance(store, dict):
        return 0

    now = utc_now()
    expires_scan = int(state.get("scan_count", 0) or 0) + 1
    marked = 0
    for key in sorted(assessment_keys):
        payload = store.get(key)
        if not isinstance(payload, dict):
            continue
        payload["source"] = "manual_override"
        payload["assessed_at"] = now
        payload["provisional_override"] = True
        payload["provisional_until_scan"] = expires_scan
        payload.pop("placeholder", None)
        marked += 1
    return marked


def clear_provisional_override_flags(
    state: dict,
    *,
    assessment_keys: set[str],
) -> int:
    """Clear provisional override flags when trusted assessments replace them."""
    if not assessment_keys:
        return 0
    store = state.get("subjective_assessments")
    if not isinstance(store, dict):
        return 0

    cleared = 0
    for key in sorted(assessment_keys):
        payload = store.get(key)
        if not isinstance(payload, dict):
            continue
        if payload.pop("provisional_override", None) is not None:
            cleared += 1
        payload.pop("provisional_until_scan", None)
        if payload.get("source") == "manual_override":
            payload["source"] = "holistic"
    return cleared


__all__ = [
    "ReviewImportConfig",
    "build_import_load_config",
    "clear_provisional_override_flags",
    "imported_assessment_keys",
    "mark_manual_override_assessments_provisional",
]
